"""Bot do Telegram: recebe texto, áudio ou foto, propõe a movimentação e só grava após confirmação."""
import asyncio
import difflib
import html
import logging
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from telegram import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from estoque import db, ia
from estoque.config import TELEGRAM_TOKEN, USUARIOS_PERMITIDOS

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

ICONE = {"entrada": "➕ Entrada", "saida": "➖ Saída", "ajuste": "🔄 Contagem"}
PROXIMO_TIPO = {"entrada": "saida", "saida": "ajuste", "ajuste": "entrada"}
TIPOS_IMAGEM = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def autorizado(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if USUARIOS_PERMITIDOS and (not user or user.id not in USUARIOS_PERMITIDOS):
            if update.effective_message:
                await update.effective_message.reply_text(
                    f"⛔ Você não está autorizado. Seu ID do Telegram é {user.id if user else '?'}."
                )
            return
        return await func(update, context)

    return wrapper


def nome_usuario(update: Update) -> str:
    u = update.effective_user
    return (u.full_name or u.username or str(u.id)) if u else ""


# ---------- montar e mostrar a proposta ----------

def descrever_proposta(prop: dict) -> str:
    linhas = []
    if prop.get("transcricao"):
        linhas.append(f"🎤 <i>Ouvi:</i> “{html.escape(prop['transcricao'])}”\n")
    if prop.get("editado"):
        linhas.append("✏️ <i>Itens editados por você:</i>\n")
    else:
        linhas.append(f"🤖 {html.escape(prop['resumo'])}\n")
    if not prop["acoes"]:
        linhas.append("<i>Nenhum item. Use ✏️ Editar itens → ➕ Adicionar, ou ❌ Cancelar.</i>")
    for a in prop["acoes"]:
        if not a["produto"]:
            linhas.append(f"{ICONE[a['tipo']]}: <b>{db.fmt(a['quantidade'])} {html.escape(a['unidade'])}</b> — "
                          "⚠️ <i>escolha o produto</i>")
            continue
        p = db.buscar_por_nome(a["produto"])
        nome = html.escape(a["produto"])
        qtd = db.fmt(a["quantidade"])
        un = html.escape(a["unidade"])
        if p and a["unidade"] != p["unidade"]:
            nome += f"\n     🔧 unidade no cadastro muda de {html.escape(p['unidade'])} para {un}"
        if p:
            atual = p["quantidade"]
            if a["tipo"] == "entrada":
                novo = atual + a["quantidade"]
            elif a["tipo"] == "saida":
                novo = atual - a["quantidade"]
            else:
                novo = a["quantidade"]
            aviso = "  ⚠️ <b>estoque insuficiente</b>" if novo < 0 else ""
            linhas.append(
                f"{ICONE[a['tipo']]}: <b>{qtd} {un}</b> — {nome}\n"
                f"     saldo {db.fmt(atual)} → {db.fmt(novo)}{aviso}"
            )
        else:
            aviso = "  ⚠️ <b>não dá para dar saída de produto novo</b>" if a["tipo"] == "saida" else ""
            linhas.append(f"{ICONE[a['tipo']]}: <b>{qtd} {un}</b> — {nome} 🆕 <i>(será cadastrado)</i>{aviso}")
    if prop.get("duvida"):
        linhas.append(f"\n❓ {html.escape(prop['duvida'])}")
    linhas.append("\n<b>Confirma?</b>")
    return "\n".join(linhas)


def teclado(pid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Confirmar", callback_data=f"ok:{pid}"),
            InlineKeyboardButton("❌ Cancelar", callback_data=f"no:{pid}"),
        ],
        [
            InlineKeyboardButton("✏️ Editar itens", callback_data=f"ed:{pid}"),
            InlineKeyboardButton("🔁 Trocar tipo", callback_data=f"tipo:{pid}"),
        ],
        [InlineKeyboardButton("💬 Corrigir falando ou escrevendo", callback_data=f"corr:{pid}")],
    ])


# ---------- editor de itens (formulário com botões) ----------

B = InlineKeyboardButton
UNIDADES = ["un", "kg", "g", "L", "ml", "cx", "pct", "dz", "fd", "m"]
POR_PAGINA = 8


def tela_principal(prop, pid):
    return descrever_proposta(prop), teclado(pid)


def tela_lista(prop, pid):
    linhas = ["✏️ <b>Editar itens</b> — toque no item que quer mudar:\n"]
    botoes_ = []
    for i, a in enumerate(prop["acoes"]):
        nome = a["produto"] or "(escolher produto)"
        rotulo = f"{i + 1}. {ICONE[a['tipo']].split()[0]} {db.fmt(a['quantidade'])} {a['unidade']} — {nome}"
        linhas.append(html.escape(rotulo))
        botoes_.append([B(rotulo[:60], callback_data=f"it:{pid}:{i}")])
    if not prop["acoes"]:
        linhas.append("<i>Nenhum item.</i>")
    botoes_.append([B("➕ Adicionar item", callback_data=f"add:{pid}")])
    botoes_.append([B("⬅️ Voltar para confirmar", callback_data=f"ver:{pid}")])
    return "\n".join(linhas), InlineKeyboardMarkup(botoes_)


def tela_item(prop, pid, i):
    a = prop["acoes"][i]
    p = db.buscar_por_nome(a["produto"]) if a["produto"] else None
    produto = html.escape(a["produto"]) if a["produto"] else "⚠️ <i>escolha o produto</i>"
    if a["produto"] and not p:
        produto += " 🆕 <i>(será cadastrado)</i>"
    texto = (
        f"✏️ <b>Item {i + 1}</b>\n\n"
        f"📦 Produto: <b>{produto}</b>\n"
        f"🔁 Tipo: <b>{ICONE[a['tipo']]}</b>\n"
        f"🔢 Quantidade: <b>{db.fmt(a['quantidade'])} {html.escape(a['unidade'])}</b>\n\n"
        "Toque no que quer mudar:"
    )
    kb = InlineKeyboardMarkup([
        [
            B("➖", callback_data=f"q:{pid}:{i}:-1"),
            B(f"✍️ {db.fmt(a['quantidade'])} {a['unidade']}", callback_data=f"dq:{pid}:{i}"),
            B("➕", callback_data=f"q:{pid}:{i}:1"),
        ],
        [
            B(f"Tipo: {ICONE[a['tipo']]}", callback_data=f"ti:{pid}:{i}"),
            B(f"Unidade: {a['unidade']}", callback_data=f"un:{pid}:{i}"),
        ],
        [B("📦 Trocar produto", callback_data=f"pr:{pid}:{i}:0")],
        [
            B("🗑 Remover item", callback_data=f"rm:{pid}:{i}"),
            B("⬅️ Voltar", callback_data=f"ed:{pid}"),
        ],
    ])
    return texto, kb


def tela_unidades(prop, pid, i):
    a = prop["acoes"][i]
    linhas = [[]]
    for k, u in enumerate(UNIDADES):
        if len(linhas[-1]) == 5:
            linhas.append([])
        linhas[-1].append(B(("• " if u == a["unidade"] else "") + u, callback_data=f"su:{pid}:{i}:{k}"))
    linhas.append([B("⬅️ Voltar", callback_data=f"it:{pid}:{i}")])
    return f"Escolha a unidade de <b>{html.escape(a['produto'] or 'item ' + str(i + 1))}</b>:", InlineKeyboardMarkup(linhas)


def tela_produtos(prop, pid, i, pagina):
    produtos = db.listar_produtos()
    total_pag = max(1, -(-len(produtos) // POR_PAGINA))
    pagina = max(0, min(pagina, total_pag - 1))
    trecho = produtos[pagina * POR_PAGINA:(pagina + 1) * POR_PAGINA]
    linhas = []
    for k in range(0, len(trecho), 2):
        linhas.append([B(p["nome"][:30], callback_data=f"sp:{pid}:{i}:{p['id']}") for p in trecho[k:k + 2]])
    if total_pag > 1:
        linhas.append([
            B("◀️", callback_data=f"pr:{pid}:{i}:{pagina - 1}"),
            B(f"{pagina + 1}/{total_pag}", callback_data=f"pr:{pid}:{i}:{pagina}"),
            B("▶️", callback_data=f"pr:{pid}:{i}:{pagina + 1}"),
        ])
    linhas.append([B("✍️ Digitar o nome", callback_data=f"dn:{pid}:{i}")])
    linhas.append([B("⬅️ Voltar", callback_data=f"it:{pid}:{i}")])
    texto = "📦 Escolha o produto" + (" ou digite um nome novo:" if produtos else " — nenhum cadastrado, digite o nome:")
    return texto, InlineKeyboardMarkup(linhas)


async def mostrar(alvo, tela):
    """Troca o conteúdo da mensagem da proposta pela tela pedida."""
    texto, kb = tela
    await alvo(texto, parse_mode=ParseMode.HTML, reply_markup=kb)


async def processar(update: Update, context: ContextTypes.DEFAULT_TYPE, texto="", imagem=None,
                    tipo_imagem="image/jpeg", origem="texto", transcricao="", aviso=None):
    msg = update.effective_message
    # Responde na hora, para o usuário saber que chegou (a IA local pode levar ~1 min).
    espera = "⏳ Analisando a foto… (pode levar ~1 min)" if imagem else "⏳ Analisando…"
    if aviso:
        await aviso.edit_text(espera)
    else:
        aviso = await msg.reply_text(espera)
    await context.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)

    propostas = context.user_data.setdefault("propostas", {})
    anterior_id = context.user_data.pop("corrigindo", None)
    anterior = propostas.get(anterior_id) if anterior_id else None

    inicio = time.monotonic()
    try:
        analise = await asyncio.to_thread(
            ia.analisar,
            texto=texto,
            imagem=imagem,
            tipo_imagem=tipo_imagem,
            proposta_anterior={"resumo": anterior["resumo"], "acoes": anterior["acoes"]} if anterior else None,
        )
    except Exception:
        log.exception("Erro ao chamar a IA")
        await aviso.edit_text(
            "😕 Deu erro ao analisar. Tente de novo em instantes.\n"
            "(Se estiver usando Ollama, confira se ele está aberto.)"
        )
        return
    log.info("Análise (%s) em %.0f s: %d ação(ões)", origem, time.monotonic() - inicio, len(analise.acoes))

    if anterior_id:
        propostas.pop(anterior_id, None)

    if not analise.acoes:
        texto_resp = f"🤖 {analise.resumo}"
        if analise.duvida:
            texto_resp += f"\n\n❓ {analise.duvida}"
        if transcricao:
            texto_resp = f"🎤 Ouvi: “{transcricao}”\n\n" + texto_resp
        await aviso.edit_text(texto_resp)
        return

    pid = uuid.uuid4().hex[:10]
    prop = {
        "acoes": [a.model_dump() for a in analise.acoes],
        "resumo": analise.resumo,
        "duvida": analise.duvida,
        "origem": origem,
        "transcricao": transcricao,
        "texto": texto,
    }
    propostas[pid] = prop
    await aviso.edit_text(descrever_proposta(prop), parse_mode=ParseMode.HTML, reply_markup=teclado(pid))
    prop["chat_id"], prop["msg_id"] = aviso.chat_id, aviso.message_id


def aplicar(prop: dict, usuario: str) -> list[str]:
    """Valida tudo antes e depois grava. Lança ValueError com a explicação se algo não puder ser feito."""
    # 1) validação
    if not prop["acoes"]:
        raise ValueError("não há nenhum item.")
    for a in prop["acoes"]:
        if not a["produto"]:
            raise ValueError("tem item sem produto escolhido.")
        p = db.buscar_por_nome(a["produto"])
        if a["tipo"] == "saida":
            if not p:
                raise ValueError(f"“{a['produto']}” não está cadastrado, não dá para dar saída.")
            if a["quantidade"] > p["quantidade"]:
                raise ValueError(
                    f"{p['nome']}: só há {db.fmt(p['quantidade'])} {p['unidade']}, "
                    f"não dá para tirar {db.fmt(a['quantidade'])}."
                )
    # 2) gravação
    obs = prop.get("transcricao") or prop.get("texto") or prop["resumo"]
    feitos = []
    for a in prop["acoes"]:
        p = db.buscar_por_nome(a["produto"])
        if p and a["unidade"] != p["unidade"]:  # usuário trocou a unidade no editor
            db.atualizar_produto(p["id"], p["nome"], a["unidade"], p["estoque_minimo"], p["categoria"])
        pid = p["id"] if p else db.criar_produto(a["produto"], unidade=a["unidade"], origem=prop["origem"], usuario=usuario)
        saldo = db.movimentar(pid, a["tipo"], a["quantidade"], origem=prop["origem"], usuario=usuario, observacao=obs[:300])
        feitos.append(f"{ICONE[a['tipo']]} {db.fmt(a['quantidade'])} {a['unidade']} — {a['produto']} (saldo: {db.fmt(saldo)})")
    return feitos


async def botoes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = update.effective_user
    if USUARIOS_PERMITIDOS and user.id not in USUARIOS_PERMITIDOS:
        await query.answer("Não autorizado", show_alert=True)
        return
    partes = query.data.split(":")
    acao, pid = partes[0], partes[1]
    i = int(partes[2]) if len(partes) > 2 else None
    extra = int(partes[3]) if len(partes) > 3 else None
    propostas = context.user_data.setdefault("propostas", {})
    prop = propostas.get(pid)
    if not prop:
        await query.answer("Essa proposta expirou.", show_alert=True)
        await query.edit_message_reply_markup(None)
        return
    if i is not None and i >= len(prop["acoes"]):
        await query.answer("Esse item não existe mais.")
        await mostrar(query.edit_message_text, tela_lista(prop, pid))
        return
    prop["chat_id"], prop["msg_id"] = query.message.chat_id, query.message.message_id
    editar = query.edit_message_text
    context.user_data.pop("digitando", None)  # outro botão cancela uma digitação pendente
    if acao in ("q", "ti", "su", "sp", "rm", "add", "tipo"):
        prop["editado"] = True

    # --- navegação do editor ---
    if acao == "ver":
        await query.answer()
        await mostrar(editar, tela_principal(prop, pid))
        return
    if acao == "ed":
        await query.answer()
        await mostrar(editar, tela_lista(prop, pid))
        return
    if acao == "it":
        await query.answer()
        await mostrar(editar, tela_item(prop, pid, i))
        return
    if acao == "q":  # ➖ / ➕
        a = prop["acoes"][i]
        a["quantidade"] = max(0, a["quantidade"] + extra)
        await query.answer(f"{db.fmt(a['quantidade'])} {a['unidade']}")
        await mostrar(editar, tela_item(prop, pid, i))
        return
    if acao == "ti":
        a = prop["acoes"][i]
        a["tipo"] = PROXIMO_TIPO[a["tipo"]]
        await query.answer(ICONE[a["tipo"]])
        await mostrar(editar, tela_item(prop, pid, i))
        return
    if acao == "un":
        await query.answer()
        await mostrar(editar, tela_unidades(prop, pid, i))
        return
    if acao == "su":
        prop["acoes"][i]["unidade"] = UNIDADES[extra]
        await query.answer(f"Unidade: {UNIDADES[extra]}")
        await mostrar(editar, tela_item(prop, pid, i))
        return
    if acao == "pr":
        await query.answer()
        await mostrar(editar, tela_produtos(prop, pid, i, extra or 0))
        return
    if acao == "sp":
        p = db.obter_produto(extra)
        if p:
            a = prop["acoes"][i]
            a["produto"], a["unidade"], a["produto_existe"] = p["nome"], p["unidade"], True
            await query.answer(p["nome"])
        else:
            await query.answer("Produto não encontrado.")
        await mostrar(editar, tela_item(prop, pid, i))
        return
    if acao == "rm":
        removido = prop["acoes"].pop(i)
        await query.answer(f"Removido: {removido['produto'] or 'item'}")
        await mostrar(editar, tela_lista(prop, pid))
        return
    if acao == "add":
        tipo = prop["acoes"][0]["tipo"] if prop["acoes"] else "entrada"
        prop["acoes"].append({"tipo": tipo, "produto": "", "produto_existe": False, "quantidade": 1, "unidade": "un"})
        await query.answer()
        await mostrar(editar, tela_produtos(prop, pid, len(prop["acoes"]) - 1, 0))
        return
    if acao in ("dq", "dn"):  # digitar quantidade exata / nome do produto
        a = prop["acoes"][i]
        pergunta = (
            f"✍️ Digite a quantidade de <b>{html.escape(a['produto'] or 'item ' + str(i + 1))}</b> "
            f"(em {html.escape(a['unidade'])}). Ex.: 12 ou 2,5"
            if acao == "dq" else
            "✍️ Digite o nome do produto. Se já existir parecido, eu uso o cadastrado."
        )
        await query.answer()
        aviso = await query.message.reply_text(
            pergunta, parse_mode=ParseMode.HTML,
            reply_markup=ForceReply(input_field_placeholder="quantidade" if acao == "dq" else "nome do produto"),
        )
        context.user_data["digitando"] = {"pid": pid, "i": i, "campo": acao, "pergunta_id": aviso.message_id}
        return

    if acao == "ok":
        try:
            feitos = await asyncio.to_thread(aplicar, prop, nome_usuario(update))
        except ValueError as e:
            await query.answer()
            await query.edit_message_text(
                descrever_proposta(prop) + f"\n\n🚫 <b>Não gravei:</b> {html.escape(str(e))}\n"
                "Use ✏️ Editar itens, 💬 Corrigir ou ❌ Cancelar.",
                parse_mode=ParseMode.HTML,
                reply_markup=teclado(pid),
            )
            return
        propostas.pop(pid, None)
        await query.answer("Gravado!")
        await query.edit_message_text("✅ <b>Registrado:</b>\n" + html.escape("\n".join(feitos)), parse_mode=ParseMode.HTML)

    elif acao == "no":
        propostas.pop(pid, None)
        await query.answer("Cancelado")
        await query.edit_message_text("❌ Cancelado. Nada foi alterado no estoque.")

    elif acao == "tipo":
        novo = PROXIMO_TIPO[prop["acoes"][0]["tipo"]]
        for a in prop["acoes"]:
            a["tipo"] = novo
        await query.answer(f"Agora: {ICONE[novo]}")
        await query.edit_message_text(descrever_proposta(prop), parse_mode=ParseMode.HTML, reply_markup=teclado(pid))

    elif acao == "corr":
        context.user_data["corrigindo"] = pid
        await query.answer()
        await query.edit_message_reply_markup(None)
        await query.message.reply_text(
            "✏️ Me diga o que está errado (texto ou áudio). Ex.: “são 15, não 12” ou “é Coca lata, não 2L”."
        )


# ---------- tipos de mensagem ----------

def aplicar_campo(prop: dict, i: int, campo: str, valor: str) -> str:
    """Aplica o valor digitado no editor. Devolve mensagem de erro ou ''."""
    a = prop["acoes"][i]
    valor = valor.strip()
    if campo == "dq":
        try:
            n = float(valor.replace(",", "."))
        except ValueError:
            return "Mande só o número, por exemplo 12 ou 2,5."
        if n <= 0:
            return "A quantidade precisa ser maior que zero."
        a["quantidade"] = n
        return ""
    if not valor:
        return "Mande o nome do produto."
    p = db.buscar_por_nome(valor)
    if not p:
        nomes = {db.normalizar(x["nome"]): x for x in db.listar_produtos()}
        parecido = difflib.get_close_matches(db.normalizar(valor), list(nomes), n=1, cutoff=0.85)
        p = nomes[parecido[0]] if parecido else None
    if p:
        a["produto"], a["unidade"], a["produto_existe"] = p["nome"], p["unidade"], True
    else:
        a["produto"], a["produto_existe"] = " ".join(valor.split()), False
    return ""


async def receber_campo(update: Update, context: ContextTypes.DEFAULT_TYPE, dig: dict):
    msg = update.message
    prop = context.user_data.get("propostas", {}).get(dig["pid"])
    if not prop or dig["i"] >= len(prop["acoes"]):
        context.user_data.pop("digitando", None)
        await msg.reply_text("Essa proposta expirou.")
        return
    erro = aplicar_campo(prop, dig["i"], dig["campo"], msg.text)
    if erro:
        await msg.reply_text(f"⚠️ {erro}", reply_markup=ForceReply())
        return
    context.user_data.pop("digitando", None)
    prop["editado"] = True
    # Limpa a pergunta e a resposta para o chat não ficar poluído (se não der, tudo bem).
    for mid in (dig["pergunta_id"], msg.message_id):
        try:
            await context.bot.delete_message(msg.chat_id, mid)
        except Exception:
            pass
    texto, kb = tela_item(prop, dig["pid"], dig["i"])
    try:
        await context.bot.edit_message_text(texto, chat_id=prop["chat_id"], message_id=prop["msg_id"],
                                            parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception:  # mensagem antiga demais para editar: manda de novo
        nova = await msg.reply_text(texto, parse_mode=ParseMode.HTML, reply_markup=kb)
        prop["chat_id"], prop["msg_id"] = nova.chat_id, nova.message_id


@autorizado
async def ao_receber_texto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    dig = context.user_data.get("digitando")
    if dig:
        await receber_campo(update, context, dig)
        return
    await processar(update, context, texto=update.message.text, origem="texto")


@autorizado
async def ao_receber_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from estoque import audio

    msg = update.message
    arquivo = msg.voice or msg.audio
    aviso = await msg.reply_text("🎤 Ouvindo o áudio…")
    await context.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)
    with tempfile.TemporaryDirectory() as pasta:
        caminho = str(Path(pasta) / "audio.ogg")
        tg_file = await arquivo.get_file()
        await tg_file.download_to_drive(caminho)
        try:
            texto = await asyncio.to_thread(audio.transcrever, caminho)
        except Exception:
            log.exception("Erro na transcrição")
            await aviso.edit_text("😕 Não consegui transcrever o áudio. Pode mandar por texto?")
            return
    if not texto:
        await aviso.edit_text("🎤 Não entendi nada no áudio. Pode repetir?")
        return
    await processar(update, context, texto=texto, origem="audio", transcricao=texto, aviso=aviso)


@autorizado
async def ao_receber_foto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg.photo:
        tg_file = await msg.photo[-1].get_file()  # maior resolução
        tipo = "image/jpeg"
    else:
        doc = msg.document
        if doc.mime_type not in TIPOS_IMAGEM:
            await msg.reply_text("Só consigo analisar imagens JPG, PNG, WEBP ou GIF.")
            return
        tg_file = await doc.get_file()
        tipo = doc.mime_type
    await context.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)
    dados = bytes(await tg_file.download_as_bytearray())
    await processar(update, context, texto=msg.caption or "", imagem=dados, tipo_imagem=tipo, origem="foto")


# ---------- comandos ----------

AJUDA = (
    "📦 <b>Controle de estoque</b>\n\n"
    "Mande uma mensagem, áudio ou foto:\n"
    "• “Chegaram 24 latas de Coca e 10 kg de arroz”\n"
    "• 🎤 “vendi duas caixas de leite”\n"
    "• 📷 foto da prateleira (legenda opcional: “entrada”, “saída” ou “contagem”)\n\n"
    "Eu sempre mostro o que entendi e só gravo depois do ✅.\n\n"
    "/estoque — saldo de todos os produtos\n"
    "/baixo — produtos abaixo do mínimo\n"
    "/relatorio — resumo de hoje e dos últimos 7 dias\n"
    "/cancelar — descarta propostas pendentes"
)


@autorizado
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        AJUDA + f"\n\n<i>Seu ID do Telegram: {update.effective_user.id}</i>", parse_mode=ParseMode.HTML
    )


@autorizado
async def cmd_estoque(update: Update, context: ContextTypes.DEFAULT_TYPE):
    produtos = db.listar_produtos()
    if not produtos:
        await update.message.reply_text("Nenhum produto cadastrado ainda.")
        return
    linhas = []
    for p in produtos:
        alerta = " ⚠️" if p["estoque_minimo"] and p["quantidade"] <= p["estoque_minimo"] else ""
        linhas.append(f"• {p['nome']}: {db.fmt(p['quantidade'])} {p['unidade']}{alerta}")
    texto = "📦 Estoque atual\n\n" + "\n".join(linhas)
    for i in range(0, len(texto), 4000):  # limite do Telegram
        await update.message.reply_text(texto[i:i + 4000])


@autorizado
async def cmd_baixo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    baixos = [p for p in db.listar_produtos() if p["estoque_minimo"] and p["quantidade"] <= p["estoque_minimo"]]
    if not baixos:
        await update.message.reply_text("✅ Nenhum produto abaixo do mínimo.")
        return
    linhas = [f"• {p['nome']}: {db.fmt(p['quantidade'])} (mín. {db.fmt(p['estoque_minimo'])}) {p['unidade']}" for p in baixos]
    await update.message.reply_text("⚠️ Abaixo do mínimo\n\n" + "\n".join(linhas))


def _bloco_periodo(titulo, inicio, fim):
    resumo = [r for r in db.resumo_periodo(inicio, fim) if r["qtd_mov"]]
    if not resumo:
        return f"<b>{titulo}</b>\nSem movimentações."
    linhas = [f"<b>{titulo}</b>"]
    for r in resumo[:15]:
        partes = []
        if r["entradas"]:
            partes.append(f"+{db.fmt(r['entradas'])}")
        if r["saidas"]:
            partes.append(f"−{db.fmt(r['saidas'])}")
        if r["ajustes"]:
            partes.append(f"ajuste {db.fmt(r['ajustes'])}")
        linhas.append(f"• {html.escape(r['nome'])}: {' / '.join(partes)} {html.escape(r['unidade'])}")
    return "\n".join(linhas)


@autorizado
async def cmd_relatorio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    hoje = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    amanha = (hoje + timedelta(days=1)).isoformat()
    texto = (
        "📊 <b>Relatório</b>\n\n"
        + _bloco_periodo("Hoje", hoje.isoformat(), amanha)
        + "\n\n"
        + _bloco_periodo("Últimos 7 dias", (hoje - timedelta(days=6)).isoformat(), amanha)
        + "\n\n<i>Relatório completo no painel.</i>"
    )
    await update.message.reply_text(texto, parse_mode=ParseMode.HTML)


@autorizado
async def cmd_cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("propostas", None)
    context.user_data.pop("corrigindo", None)
    context.user_data.pop("digitando", None)
    await update.message.reply_text("Propostas pendentes descartadas.")


def aquecer():
    """Carrega Ollama e Whisper na memória já na inicialização, para a 1ª mensagem não esperar."""
    t = time.time()
    try:
        ia.aquecer()
        from estoque import audio
        audio._modelo()
        log.info("Modelos carregados em %.0f s", time.time() - t)
    except Exception:
        log.warning("Não consegui pré-carregar os modelos (o bot funciona, só a 1ª mensagem demora)", exc_info=True)


def main():
    if not TELEGRAM_TOKEN:
        raise SystemExit("Defina TELEGRAM_TOKEN no arquivo .env (veja o README).")
    db.iniciar()
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler(["start", "ajuda", "help"], cmd_start))
    app.add_handler(CommandHandler("estoque", cmd_estoque))
    app.add_handler(CommandHandler("baixo", cmd_baixo))
    app.add_handler(CommandHandler("relatorio", cmd_relatorio))
    app.add_handler(CommandHandler("cancelar", cmd_cancelar))
    app.add_handler(CallbackQueryHandler(botoes))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, ao_receber_audio))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, ao_receber_foto))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ao_receber_texto))
    log.info("Bot rodando. Ctrl+C para parar.")
    threading.Thread(target=aquecer, daemon=True).start()
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
