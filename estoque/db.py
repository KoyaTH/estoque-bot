"""Banco de dados SQLite: produtos e movimentações."""
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime

from .config import DB_PATH

ESQUEMA = """
CREATE TABLE IF NOT EXISTS produtos (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    nome            TEXT NOT NULL,
    nome_busca      TEXT NOT NULL UNIQUE,
    unidade         TEXT NOT NULL DEFAULT 'un',
    quantidade      REAL NOT NULL DEFAULT 0,
    estoque_minimo  REAL NOT NULL DEFAULT 0,
    categoria       TEXT NOT NULL DEFAULT '',
    criado_em       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS movimentacoes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id  INTEGER NOT NULL REFERENCES produtos(id) ON DELETE CASCADE,
    tipo        TEXT NOT NULL CHECK (tipo IN ('entrada', 'saida', 'ajuste')),
    quantidade  REAL NOT NULL,
    saldo_apos  REAL NOT NULL,
    origem      TEXT NOT NULL DEFAULT 'painel',
    usuario     TEXT NOT NULL DEFAULT '',
    observacao  TEXT NOT NULL DEFAULT '',
    criado_em   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mov_data ON movimentacoes(criado_em);
"""


class EstoqueInsuficiente(Exception):
    pass


def normalizar(texto: str) -> str:
    """Minúsculo, sem acento e sem espaços extras — usado para achar produtos."""
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return " ".join(t.lower().split())


def agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def conexao():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def iniciar():
    with conexao() as con:
        con.executescript(ESQUEMA)


# ---------- produtos ----------

def listar_produtos():
    with conexao() as con:
        return [dict(r) for r in con.execute("SELECT * FROM produtos ORDER BY nome")]


def obter_produto(produto_id: int):
    with conexao() as con:
        r = con.execute("SELECT * FROM produtos WHERE id = ?", (produto_id,)).fetchone()
        return dict(r) if r else None


def buscar_por_nome(nome: str):
    with conexao() as con:
        r = con.execute("SELECT * FROM produtos WHERE nome_busca = ?", (normalizar(nome),)).fetchone()
        return dict(r) if r else None


def criar_produto(nome, unidade="un", quantidade=0, estoque_minimo=0, categoria="", origem="painel", usuario=""):
    nome = " ".join(nome.split())
    if not nome:
        raise ValueError("Nome vazio")
    with conexao() as con:
        cur = con.execute(
            "INSERT INTO produtos (nome, nome_busca, unidade, quantidade, estoque_minimo, categoria, criado_em)"
            " VALUES (?, ?, ?, 0, ?, ?, ?)",
            (nome, normalizar(nome), unidade or "un", estoque_minimo or 0, categoria or "", agora()),
        )
        pid = cur.lastrowid
    if quantidade:
        movimentar(pid, "entrada", quantidade, origem=origem, usuario=usuario, observacao="Cadastro inicial")
    return pid


def atualizar_produto(produto_id, nome, unidade, estoque_minimo, categoria):
    nome = " ".join(nome.split())
    with conexao() as con:
        con.execute(
            "UPDATE produtos SET nome=?, nome_busca=?, unidade=?, estoque_minimo=?, categoria=? WHERE id=?",
            (nome, normalizar(nome), unidade or "un", estoque_minimo or 0, categoria or "", produto_id),
        )


def excluir_produto(produto_id):
    with conexao() as con:
        con.execute("DELETE FROM produtos WHERE id = ?", (produto_id,))


# ---------- movimentações ----------

def movimentar(produto_id, tipo, quantidade, origem="painel", usuario="", observacao=""):
    """Registra entrada, saída ou ajuste (ajuste = define o saldo exato). Retorna o novo saldo."""
    if tipo not in ("entrada", "saida", "ajuste"):
        raise ValueError(f"Tipo inválido: {tipo}")
    quantidade = float(quantidade)
    if quantidade < 0 or (tipo != "ajuste" and quantidade == 0):
        raise ValueError("Quantidade inválida")
    with conexao() as con:
        r = con.execute("SELECT nome, quantidade FROM produtos WHERE id = ?", (produto_id,)).fetchone()
        if not r:
            raise ValueError("Produto não encontrado")
        atual = r["quantidade"]
        if tipo == "entrada":
            novo, delta = atual + quantidade, quantidade
        elif tipo == "saida":
            if quantidade > atual:
                raise EstoqueInsuficiente(f"{r['nome']}: só há {fmt(atual)} em estoque")
            novo, delta = atual - quantidade, quantidade
        else:
            novo, delta = quantidade, quantidade - atual
        con.execute("UPDATE produtos SET quantidade = ? WHERE id = ?", (novo, produto_id))
        con.execute(
            "INSERT INTO movimentacoes (produto_id, tipo, quantidade, saldo_apos, origem, usuario, observacao, criado_em)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (produto_id, tipo, delta, novo, origem, usuario, observacao, agora()),
        )
        return novo


def listar_movimentacoes(inicio=None, fim=None, produto_id=None, limite=None):
    sql = (
        "SELECT m.*, p.nome AS produto, p.unidade FROM movimentacoes m"
        " JOIN produtos p ON p.id = m.produto_id WHERE 1=1"
    )
    args = []
    if inicio:
        sql += " AND m.criado_em >= ?"
        args.append(inicio)
    if fim:
        sql += " AND m.criado_em < ?"
        args.append(fim)
    if produto_id:
        sql += " AND m.produto_id = ?"
        args.append(produto_id)
    sql += " ORDER BY m.criado_em DESC, m.id DESC"
    if limite:
        sql += f" LIMIT {int(limite)}"
    with conexao() as con:
        return [dict(r) for r in con.execute(sql, args)]


def resumo_periodo(inicio, fim):
    """Totais de entrada e saída por produto no período."""
    with conexao() as con:
        rows = con.execute(
            """SELECT p.id, p.nome, p.unidade, p.quantidade AS saldo, p.estoque_minimo,
                      COALESCE(SUM(CASE WHEN m.tipo='entrada' THEN m.quantidade END), 0) AS entradas,
                      COALESCE(SUM(CASE WHEN m.tipo='saida' THEN m.quantidade END), 0) AS saidas,
                      COALESCE(SUM(CASE WHEN m.tipo='ajuste' THEN m.quantidade END), 0) AS ajustes,
                      COUNT(m.id) AS qtd_mov
               FROM produtos p
               LEFT JOIN movimentacoes m ON m.produto_id = p.id AND m.criado_em >= ? AND m.criado_em < ?
               GROUP BY p.id ORDER BY saidas DESC, p.nome""",
            (inicio, fim),
        )
        return [dict(r) for r in rows]


def movimentos_por_dia(inicio, fim):
    with conexao() as con:
        rows = con.execute(
            """SELECT substr(criado_em, 1, 10) AS dia,
                      SUM(CASE WHEN tipo='entrada' THEN quantidade ELSE 0 END) AS entradas,
                      SUM(CASE WHEN tipo='saida' THEN quantidade ELSE 0 END) AS saidas
               FROM movimentacoes WHERE criado_em >= ? AND criado_em < ?
               GROUP BY dia ORDER BY dia""",
            (inicio, fim),
        )
        return [dict(r) for r in rows]


def versao() -> str:
    """Muda sempre que o estoque muda (movimentação, cadastro, edição ou exclusão).
    O painel consulta isso a cada poucos segundos para se atualizar sozinho."""
    import hashlib

    with conexao() as con:
        ultima = con.execute("SELECT COALESCE(MAX(id), 0) FROM movimentacoes").fetchone()[0]
        produtos = con.execute(
            "SELECT id, nome, unidade, quantidade, estoque_minimo, categoria FROM produtos ORDER BY id"
        ).fetchall()
    assinatura = hashlib.md5(repr([tuple(p) for p in produtos]).encode()).hexdigest()[:12]
    return f"{ultima}-{assinatura}"


def fmt(n) -> str:
    """Mostra 3.0 como '3' e 2.5 como '2,5'."""
    n = float(n)
    return str(int(n)) if n == int(n) else f"{n:.2f}".rstrip("0").replace(".", ",")
