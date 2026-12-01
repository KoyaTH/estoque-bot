"""Análise de mensagens e fotos com IA (Claude ou Ollama, escolhido no .env).

Recebe texto (ou transcrição de áudio) e/ou uma foto, junto com a lista de produtos
cadastrados, e devolve as movimentações propostas. Nada é gravado aqui — o bot sempre
pede confirmação antes.
"""
import base64
import difflib
import json
import logging
import re
from functools import lru_cache
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, ValidationError

from . import db
from .config import (
    IA_FOTO,
    IA_TEXTO,
    MODELO_CLAUDE,
    OLLAMA_MODELO_FOTO,
    OLLAMA_MODELO_TEXTO,
    OLLAMA_URL,
)

log = logging.getLogger("ia")
KEEP_ALIVE = "12h"  # modelo fica na RAM (~3 GB) por 12 h sem uso antes de ser descarregado


class Acao(BaseModel):
    tipo: Literal["entrada", "saida", "ajuste"] = Field(
        description="entrada = chegou/comprou/adicionar; saida = vendeu/usou/retirar; "
        "ajuste = contagem de inventário que define o saldo exato"
    )
    produto: str = Field(description="Nome EXATO do produto cadastrado, ou o nome sugerido se for novo")
    produto_existe: bool = Field(description="true se o produto já está na lista de cadastrados")
    quantidade: float = Field(description="Quantidade (sempre positiva)")
    unidade: str = Field(description="Unidade: un, kg, cx, L, pct...")


class Analise(BaseModel):
    acoes: List[Acao] = Field(description="Movimentações entendidas. Vazio se não houver nada claro.")
    resumo: str = Field(default="", description="Frase curta em português explicando o que foi entendido/contado")
    duvida: str = Field(default="", description="Pergunta ao usuário se algo estiver ambíguo; vazio se estiver tudo claro")


SISTEMA = """Você é o assistente de controle de estoque de um pequeno negócio brasileiro.
O usuário manda mensagens de texto, transcrições de áudio ou fotos pelo Telegram para
registrar entradas e saídas de produtos. Sua tarefa é transformar isso em movimentações.

Regras:
- Associe cada item ao produto cadastrado mais provável (ignore acento, plural, maiúsculas,
  apelidos óbvios: "coca" -> "Coca-Cola 2L" se for o único parecido). Use o nome EXATO da lista.
- Se nenhum cadastrado servir, marque produto_existe=false e sugira um nome limpo.
- Se houver dois ou mais produtos parecidos e não der para saber qual é, pergunte em "duvida".
- Palavras como "chegou", "comprei", "entrou", "repus", "adiciona" = entrada.
  "Vendi", "saiu", "usei", "tirei", "baixa", "retira", "perdeu", "quebrou" = saida.
  "Tem X", "contei X", "sobrou X", "inventário" = ajuste (define o saldo).
- Números por extenso viram números ("duas dúzias" = 24, "meia dúzia" = 6, "uma caixa com 12" = 12
  se a unidade do produto for un).
- FOTOS: conte com cuidado cada unidade visível do item. Se houver caixas fechadas, conte as caixas e
  diga isso no resumo. Se a legenda não disser se é entrada, saída ou contagem, use "ajuste" e
  explique no resumo que é a contagem atual. Se a foto não tiver nada contável, devolva acoes vazio
  e explique no resumo. No resumo, diga como contou (ex.: "3 fileiras de 4 = 12 latas").
- Nunca invente quantidades que não foram ditas ou vistas. Na dúvida, pergunte.
- Responda sempre em português do Brasil."""

# Ollama roda na CPU e gera ~5 palavras/s: cada palavra da resposta custa tempo.
# Por isso pede uma linha curta por produto em vez de JSON, e o prompt fixo vem primeiro
# para o Ollama reaproveitar o que já processou. O modelo só extrai o que o usuário falou;
# quem associa ao produto cadastrado é o código (_achar_produto), que erra menos que um modelo pequeno.
SISTEMA_OLLAMA = """Você registra entradas e saídas de estoque de um pequeno negócio brasileiro.
Leia a mensagem do usuário e responda SOMENTE com uma linha por produto citado, sem pular nenhum, no formato:
TIPO | QUANTIDADE | UNIDADE | PRODUTO

- TIPO: entrada (chegou, comprei, entrou, repus, recebi), saida (vendi, saiu, usei, tirei, baixa, perdeu, quebrou) ou ajuste (tem, contei, sobrou, inventário: define o saldo).
- QUANTIDADE: número positivo. Por extenso vira número. Dúzias viram unidades: "duas dúzias de ovos" = 24 un, "meia dúzia" = 6 un.
- UNIDADE: un, kg, g, L, ml, cx, pct...
- PRODUTO: o nome do produto com as palavras que o usuário usou, no singular, sem a quantidade. Se a mensagem trouxer uma proposta anterior, use os nomes dela.
- Nunca invente quantidades. Sem markdown, sem explicação.

Formato de exemplo (nomes só de ilustração):
saida | 6 | un | produto x
entrada | 2 | kg | produto y"""


def _contexto_produtos(com_saldo: bool = True) -> str:
    produtos = db.listar_produtos()
    if not produtos:
        return "Nenhum produto cadastrado ainda."
    if com_saldo:
        linhas = [f"- {p['nome']} ({p['unidade']}) — saldo atual {db.fmt(p['quantidade'])}" for p in produtos]
    else:
        # Em fotos, sem o saldo: modelos pequenos copiam o número da lista em vez de contar.
        linhas = [f"- {p['nome']}" for p in produtos]
    return "Produtos cadastrados:\n" + "\n".join(linhas)


def _texto_pedido(texto: str, tem_imagem: bool, proposta_anterior: Optional[dict], com_produtos: bool = True) -> str:
    # No Ollama o modelo não vê a lista: só extrai, e _achar_produto associa (com_produtos=False).
    partes = [_contexto_produtos(com_saldo=not tem_imagem)] if com_produtos else []
    if tem_imagem:
        partes.append(
            "A quantidade deve vir SOMENTE da contagem do que aparece na foto. "
            "Conte fileira por fileira e some. Explique a conta no resumo."
        )
    if proposta_anterior:
        partes.append(
            "Você tinha proposto isto, mas o usuário pediu uma correção. Refaça a proposta completa "
            "aplicando a correção:\n"
            + (json.dumps(proposta_anterior, ensure_ascii=False) if com_produtos else _proposta_em_linhas(proposta_anterior))
        )
        partes.append(f"Correção do usuário: {texto}")
    elif tem_imagem:
        partes.append(f"Legenda da foto: {texto}" if texto else "A foto foi enviada sem legenda.")
    else:
        partes.append(f"Mensagem do usuário: {texto}")
    return "\n\n".join(partes)


def _proposta_em_linhas(proposta: dict) -> str:
    acoes = proposta.get("acoes", []) if isinstance(proposta, dict) else []
    if not acoes:
        return json.dumps(proposta, ensure_ascii=False)
    return "\n".join(f"{a['tipo']} | {db.fmt(a['quantidade'])} | {a.get('unidade', 'un')} | {a['produto']}" for a in acoes)


# ---------- Claude ----------

@lru_cache(maxsize=1)
def _cliente_claude():
    import anthropic

    return anthropic.Anthropic()


def _analisar_claude(pedido: str, imagem: Optional[bytes], tipo_imagem: str) -> Analise:
    conteudo = []
    if imagem:
        conteudo.append({
            "type": "image",
            "source": {"type": "base64", "media_type": tipo_imagem, "data": base64.standard_b64encode(imagem).decode()},
        })
    conteudo.append({"type": "text", "text": pedido})
    resposta = _cliente_claude().beta.messages.parse(
        model=MODELO_CLAUDE,
        max_tokens=16000,
        system=SISTEMA,
        messages=[{"role": "user", "content": conteudo}],
        output_format=Analise,
        output_config={"effort": "medium"},
        # Se o modelo recusar por engano, a API tenta de novo num modelo reserva.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if resposta.stop_reason == "refusal" or resposta.parsed_output is None:
        return Analise(acoes=[], resumo="Não consegui analisar essa mensagem.", duvida="Pode reformular?")
    return resposta.parsed_output


# ---------- Ollama ----------

@lru_cache(maxsize=1)
def _cliente_ollama():
    import ollama

    return ollama.Client(host=OLLAMA_URL)


def _contar_foto_ollama(imagem: bytes, legenda: str) -> str:
    """Passo 1 das fotos no Ollama: pergunta curta e direta, só para contar.
    Modelos pequenos contam bem assim, mas se perdem com instruções longas."""
    pergunta = (
        "Quais produtos aparecem nesta foto e quantas unidades de cada um? "
        "Conte com cuidado. Responda uma linha por produto, no formato: QUANTIDADE x PRODUTO. "
        "Se não houver nada para contar, responda: NADA."
    )
    if legenda:
        pergunta += f"\nDica do usuário sobre a foto: {legenda}"
    resposta = _cliente_ollama().chat(
        model=OLLAMA_MODELO_FOTO,
        messages=[{"role": "user", "content": pergunta, "images": [imagem]}],
        options={"temperature": 0},
        keep_alive=KEEP_ALIVE,
    )
    return resposta.message.content.strip()


PALAVRAS_ENTRADA = ("entrada", "chegou", "chegaram", "comprei", "entrou", "repus", "recebi", "adiciona")
PALAVRAS_SAIDA = ("saida", "vendi", "vendeu", "saiu", "retirei", "tirei", "baixa", "usei", "perda", "quebr")


def _tipo_pela_legenda(legenda: str) -> str:
    leg = db.normalizar(legenda)
    if any(p in leg for p in PALAVRAS_SAIDA):
        return "saida"
    if any(p in leg for p in PALAVRAS_ENTRADA):
        return "entrada"
    return "ajuste"  # sem indicação: é contagem do que tem


TIPOS = {"entrada": "entrada", "saida": "saida", "saída": "saida", "ajuste": "ajuste"}


def _ler_linhas(bruto: str) -> Analise:
    """Converte 'tipo | qtd | unidade | produto' (uma por linha) em Analise."""
    acoes, duvidas = [], []
    for linha in bruto.replace("`", "").splitlines():
        partes = [x.strip(" *-\t") for x in linha.split("|")]
        if partes and db.normalizar(partes[0]) == "duvida" and len(partes) > 1:
            duvidas.append(" | ".join(partes[1:]))
            continue
        if len(partes) < 3:
            continue
        tipo = TIPOS.get(partes[0].lower())
        try:
            qtd = float(partes[1].replace(",", "."))
        except ValueError:
            continue
        if not tipo:
            continue
        unidade, produto = (partes[2], " | ".join(partes[3:])) if len(partes) >= 4 else ("un", partes[2])
        acoes.append(Acao(tipo=tipo, produto=produto, produto_existe=False, quantidade=qtd, unidade=unidade or "un"))
    return Analise(acoes=acoes, resumo="", duvida=" ".join(duvidas))


def _analisar_ollama(pedido: str, modelo: str) -> Analise:
    resposta = _cliente_ollama().chat(
        model=modelo,
        messages=[
            {"role": "system", "content": SISTEMA_OLLAMA},
            {"role": "user", "content": pedido},
        ],
        options={"temperature": 0, "num_ctx": 4096, "num_predict": 300},
        keep_alive=KEEP_ALIVE,  # mantém o modelo carregado na memória entre mensagens
    )
    bruto = resposta.message.content
    analise = _ler_linhas(bruto)
    if not analise.acoes and not analise.duvida:
        log.warning("Resposta do Ollama sem itens: %s", bruto)
    analise.resumo = "Entendi isto:" if analise.acoes else "Não encontrei nenhuma movimentação nessa mensagem."
    if not analise.acoes and not analise.duvida:
        analise.duvida = "Pode reformular? Ex.: \"saiu 3 coca\" ou \"chegaram 10 arroz\"."
    return analise


def aquecer() -> None:
    """Carrega o modelo de texto do Ollama na memória já na inicialização do bot."""
    if IA_TEXTO == "ollama" or IA_FOTO == "ollama":
        modelo = OLLAMA_MODELO_TEXTO if IA_TEXTO == "ollama" else OLLAMA_MODELO_FOTO
        _cliente_ollama().generate(model=modelo, prompt="", keep_alive=KEEP_ALIVE)


# ---------- entrada principal ----------

PALAVRAS_VAZIAS = {"de", "da", "do", "das", "dos", "com", "sem", "para", "pra", "e"}


def _tokens(texto: str) -> list:
    """Palavras significativas, sem acento e no singular simples (ovos -> ovo)."""
    t = re.sub(r"[^a-z0-9 ]", " ", db.normalizar(texto))
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in t.split() if w not in PALAVRAS_VAZIAS]


def _achar_produto(nome: str, produtos: list):
    """Devolve (produto, candidatos): o cadastrado que corresponde ao nome falado, ou a
    lista de candidatos quando há mais de um possível (ex.: "acrílico" com dois acrílicos)."""
    por_chave = {db.normalizar(p["nome"]): p for p in produtos}
    chave = db.normalizar(re.sub(r"\s*\([^)]*\)\s*$", "", nome))  # tira "(un)" do fim
    if chave in por_chave:
        return por_chave[chave], []
    parecido = difflib.get_close_matches(chave, list(por_chave), n=1, cutoff=0.85)
    if parecido:
        return por_chave[parecido[0]], []
    falado = _tokens(nome)
    if not falado:
        return None, []
    # Todas as palavras faladas aparecem (como início de palavra) no nome cadastrado.
    candidatos = [p for p in produtos
                  if all(any(t.startswith(f) or f.startswith(t) and len(t) >= 3 for t in _tokens(p["nome"])) for f in falado)]
    if len(candidatos) == 1:
        return candidatos[0], []
    return None, candidatos


def _corrigir_nomes(analise: Analise) -> Analise:
    """Associa cada item ao produto cadastrado (o código decide, não o modelo)."""
    produtos = db.listar_produtos()
    acoes, vistos, duvidas = [], set(), [analise.duvida] if analise.duvida else []
    for a in analise.acoes:
        if a.quantidade <= 0 or not a.produto.strip():
            continue
        p, candidatos = _achar_produto(a.produto, produtos)
        if p:
            a.produto, a.unidade, a.produto_existe = p["nome"], p["unidade"], True
        else:
            a.produto_existe = False
            a.produto = a.produto.strip()[:1].upper() + a.produto.strip()[1:]
            if candidatos:
                nomes = " ou ".join(c["nome"] for c in candidatos[:4])
                duvidas.append(f"\"{a.produto}\" é {nomes}? Use ✏️ Editar itens → 📦 Trocar produto.")
        repetida = (a.tipo, db.normalizar(a.produto), a.quantidade)
        if repetida in vistos:  # modelos pequenos às vezes repetem a mesma ação
            continue
        vistos.add(repetida)
        acoes.append(a)
    analise.acoes = acoes
    analise.duvida = " ".join(duvidas)
    return analise


def analisar(
    texto: str = "",
    imagem: Optional[bytes] = None,
    tipo_imagem: str = "image/jpeg",
    proposta_anterior: Optional[dict] = None,
) -> Analise:
    """Escolhe a IA conforme o .env (IA_TEXTO / IA_FOTO) e devolve a análise estruturada."""
    for nome, valor in (("IA_TEXTO", IA_TEXTO), ("IA_FOTO", IA_FOTO)):
        if valor not in ("claude", "ollama"):
            raise ValueError(f"{nome}={valor!r} no .env — use 'claude' ou 'ollama'")

    if imagem and IA_FOTO == "claude":
        analise = _analisar_claude(_texto_pedido(texto, True, proposta_anterior), imagem, tipo_imagem)
    elif imagem:
        # Ollama: conta na foto e depois interpreta a contagem como texto.
        contagem = _contar_foto_ollama(imagem, texto)
        log.info("Contagem da foto: %s", contagem)
        descricao = (
            f"O usuário mandou uma FOTO. Contagem feita na foto:\n{contagem}\n"
            f"Legenda da foto: {texto or '(sem legenda)'}\n"
            "Se a legenda não disser se é entrada ou saída, use tipo \"ajuste\" (contagem do saldo). "
            "Use as quantidades da contagem, não o saldo atual. No resumo, diga que foi contado na foto."
        )
        if IA_TEXTO == "claude":
            analise = _analisar_claude(_texto_pedido(descricao, False, proposta_anterior), None, tipo_imagem)
        else:
            analise = _analisar_ollama(_texto_pedido(descricao, False, proposta_anterior, False), OLLAMA_MODELO_TEXTO)
        if not proposta_anterior:
            # O tipo vem da legenda, não do palpite do modelo pequeno; e um produto aparece só uma vez.
            tipo = _tipo_pela_legenda(texto)
            unicos = {}
            for a in analise.acoes:
                a.tipo = tipo
                unicos.setdefault(db.normalizar(a.produto), a)
            analise.acoes = list(unicos.values())
            analise.resumo = f"Contei na foto: {contagem}"
    elif IA_TEXTO == "claude":
        analise = _analisar_claude(_texto_pedido(texto, False, proposta_anterior), None, tipo_imagem)
    else:
        analise = _analisar_ollama(_texto_pedido(texto, False, proposta_anterior, False), OLLAMA_MODELO_TEXTO)
    return _corrigir_nomes(analise)
