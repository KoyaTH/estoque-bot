"""Painel web: dashboard, cadastro de produtos e relatório."""
import csv
import io
from datetime import datetime, timedelta
from functools import wraps

from flask import Flask, Response, flash, redirect, render_template, request, url_for

from estoque import db
from estoque.config import PAINEL_PORTA, PAINEL_SENHA

app = Flask(__name__)
app.secret_key = "estoque-painel"
app.jinja_env.filters["fmt"] = db.fmt
app.jinja_env.filters["data"] = lambda s: datetime.fromisoformat(s).strftime("%d/%m/%Y %H:%M") if s else ""


@app.before_request
def exigir_senha():
    """Se PAINEL_SENHA estiver definida no .env, pede usuário/senha (usuário qualquer)."""
    if not PAINEL_SENHA:
        return
    auth = request.authorization
    if not auth or auth.password != PAINEL_SENHA:
        return Response("Senha necessária", 401, {"WWW-Authenticate": 'Basic realm="Estoque"'})


def _num(valor, padrao=0.0):
    try:
        return float(str(valor).replace(",", ".")) if str(valor).strip() else padrao
    except ValueError:
        return padrao


def _periodo():
    hoje = datetime.now().date()
    de = request.args.get("de") or (hoje - timedelta(days=29)).isoformat()
    ate = request.args.get("ate") or hoje.isoformat()
    fim = (datetime.fromisoformat(ate) + timedelta(days=1)).isoformat()
    return de, ate, datetime.fromisoformat(de).isoformat(), fim


@app.route("/")
def dashboard():
    hoje = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    amanha = (hoje + timedelta(days=1)).isoformat()
    inicio30 = (hoje - timedelta(days=29)).isoformat()
    produtos = db.listar_produtos()
    baixos = [p for p in produtos if p["estoque_minimo"] and p["quantidade"] <= p["estoque_minimo"]]

    por_dia = {r["dia"]: r for r in db.movimentos_por_dia(inicio30, amanha)}
    dias = [(hoje - timedelta(days=i)).date().isoformat() for i in range(29, -1, -1)]
    grafico = {
        "labels": [datetime.fromisoformat(d).strftime("%d/%m") for d in dias],
        "entradas": [por_dia.get(d, {}).get("entradas", 0) for d in dias],
        "saidas": [por_dia.get(d, {}).get("saidas", 0) for d in dias],
    }
    top_saidas = [r for r in db.resumo_periodo(inicio30, amanha) if r["saidas"]][:8]
    return render_template(
        "dashboard.html",
        total_produtos=len(produtos),
        total_unidades=sum(p["quantidade"] for p in produtos),
        baixos=baixos,
        mov_hoje=len(db.listar_movimentacoes(hoje.isoformat(), amanha)),
        ultimas=db.listar_movimentacoes(limite=12),
        grafico=grafico,
        top_saidas=top_saidas,
    )


@app.route("/api/versao")
def api_versao():
    return {"versao": db.versao()}


@app.route("/produtos")
def produtos():
    return render_template("produtos.html", produtos=db.listar_produtos())


@app.post("/produtos/novo")
def produto_novo():
    f = request.form
    try:
        db.criar_produto(
            f["nome"], unidade=f.get("unidade", "un").strip(), quantidade=_num(f.get("quantidade")),
            estoque_minimo=_num(f.get("estoque_minimo")), categoria=f.get("categoria", "").strip(),
        )
        flash(f"Produto “{f['nome']}” cadastrado.", "ok")
    except Exception as e:
        flash(f"Não foi possível cadastrar: {'já existe um produto com esse nome' if 'UNIQUE' in str(e) else e}", "erro")
    return redirect(url_for("produtos"))


@app.post("/produtos/<int:pid>/editar")
def produto_editar(pid):
    f = request.form
    try:
        db.atualizar_produto(pid, f["nome"], f.get("unidade", "un").strip(), _num(f.get("estoque_minimo")), f.get("categoria", "").strip())
        flash("Produto atualizado.", "ok")
    except Exception as e:
        flash(f"Erro ao atualizar: {e}", "erro")
    return redirect(url_for("produtos"))


@app.post("/produtos/<int:pid>/excluir")
def produto_excluir(pid):
    p = db.obter_produto(pid)
    db.excluir_produto(pid)
    flash(f"Produto “{p['nome'] if p else pid}” excluído (com o histórico dele).", "ok")
    return redirect(url_for("produtos"))


@app.post("/produtos/<int:pid>/movimentar")
def produto_movimentar(pid):
    f = request.form
    try:
        db.movimentar(pid, f["tipo"], _num(f.get("quantidade"), -1), origem="painel", usuario="painel",
                      observacao=f.get("observacao", "").strip())
        flash("Movimentação registrada.", "ok")
    except Exception as e:
        flash(f"Não registrado: {e}", "erro")
    return redirect(request.referrer or url_for("produtos"))


@app.post("/produtos/importar")
def produtos_importar():
    """Importa CSV com colunas: nome, unidade, quantidade, estoque_minimo, categoria (só nome é obrigatório)."""
    arquivo = request.files.get("arquivo")
    if not arquivo or not arquivo.filename:
        flash("Escolha um arquivo CSV.", "erro")
        return redirect(url_for("produtos"))
    bruto = arquivo.read()
    texto = bruto.decode("utf-8-sig", errors="ignore") if bruto[:3] == b"\xef\xbb\xbf" else None
    if texto is None:
        try:
            texto = bruto.decode("utf-8")
        except UnicodeDecodeError:
            texto = bruto.decode("latin-1")
    dialeto = csv.Sniffer().sniff(texto[:2000], delimiters=",;\t")
    leitor = csv.DictReader(io.StringIO(texto), dialect=dialeto)
    leitor.fieldnames = [db.normalizar(c).replace(" ", "_") for c in leitor.fieldnames or []]
    novos = pulados = 0
    for linha in leitor:
        nome = (linha.get("nome") or linha.get("produto") or "").strip()
        if not nome or db.buscar_por_nome(nome):
            pulados += 1
            continue
        db.criar_produto(
            nome, unidade=(linha.get("unidade") or "un").strip(), quantidade=_num(linha.get("quantidade")),
            estoque_minimo=_num(linha.get("estoque_minimo") or linha.get("minimo")),
            categoria=(linha.get("categoria") or "").strip(), usuario="importação",
        )
        novos += 1
    flash(f"Importação: {novos} produtos novos, {pulados} linhas ignoradas (vazias ou já cadastrados).", "ok")
    return redirect(url_for("produtos"))


@app.route("/relatorio")
def relatorio():
    de, ate, inicio, fim = _periodo()
    resumo = db.resumo_periodo(inicio, fim)
    movs = db.listar_movimentacoes(inicio, fim)
    totais = {
        "entradas": sum(r["entradas"] for r in resumo),
        "saidas": sum(r["saidas"] for r in resumo),
        "movimentacoes": len(movs),
        "produtos_movimentados": sum(1 for r in resumo if r["qtd_mov"]),
    }
    por_origem = {}
    for m in movs:
        por_origem[m["origem"]] = por_origem.get(m["origem"], 0) + 1
    return render_template("relatorio.html", de=de, ate=ate, resumo=resumo, movs=movs, totais=totais,
                           por_origem=por_origem, gerado=datetime.now())


@app.route("/relatorio.csv")
def relatorio_csv():
    de, ate, inicio, fim = _periodo()
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=";")
    w.writerow(["data", "produto", "tipo", "quantidade", "unidade", "saldo_apos", "origem", "usuario", "observacao"])
    for m in reversed(db.listar_movimentacoes(inicio, fim)):
        w.writerow([m["criado_em"].replace("T", " "), m["produto"], m["tipo"], db.fmt(m["quantidade"]),
                    m["unidade"], db.fmt(m["saldo_apos"]), m["origem"], m["usuario"], m["observacao"]])
    # BOM para o Excel abrir com acentos corretos
    return Response("﻿" + saida.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=movimentacoes_{de}_a_{ate}.csv"})


if __name__ == "__main__":
    db.iniciar()
    print(f"Painel em http://localhost:{PAINEL_PORTA}")
    app.run(host="0.0.0.0", port=PAINEL_PORTA, debug=False)
