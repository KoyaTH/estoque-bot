# 📦 estoque-bot — estoque pelo Telegram

Mande **texto, áudio ou foto** no Telegram e o bot entende o que entrou ou saiu do estoque.
Se for foto, ele **conta os itens**. Ele **sempre mostra o que entendeu e pergunta antes de gravar**.
Um painel web mostra o **dashboard** e o **relatório**.

```
Telegram ──► bot.py ──► Ollama ou Claude (entende texto / conta itens na foto)
   ▲            │        Whisper (transcreve áudio, roda no seu PC)
   │            ▼
   └── ✅ Confirmar / ✏️ Editar itens / 💬 Corrigir / ❌ Cancelar
                │
                ▼
          estoque.db (SQLite) ◄── painel.py (dashboard, produtos, relatório)
```

## Instalação (Windows)

Precisa de Python 3.10 ou mais novo.

1. Baixe o projeto e instale as dependências:
   ```powershell
   git clone https://github.com/KoyaTH/estoque-bot.git
   cd estoque-bot
   python -m venv .venv
   .\.venv\Scripts\pip install -r requirements.txt
   ```
2. Crie o bot: no Telegram, fale com **@BotFather**, mande `/newbot` e copie o token.
3. Escolha a IA (veja [Escolher a IA](#escolher-a-ia)). Para usar o Ollama, instale em https://ollama.com e baixe o modelo:
   ```powershell
   ollama pull gemma3:4b
   ```
4. Copie `.env.example` para `.env` e preencha `TELEGRAM_TOKEN` (e `ANTHROPIC_API_KEY` se for usar o Claude).
5. Rode (em dois terminais, ou com os atalhos `iniciar_bot.bat` e `iniciar_painel.bat`):
   ```powershell
   .\.venv\Scripts\python bot.py
   ```
   ```powershell
   .\.venv\Scripts\python painel.py
   ```
6. Abra o painel em http://localhost:5000 e cadastre os produtos (ou importe `produtos_exemplo.csv`).
7. No Telegram, mande `/start` para o bot. Ele mostra **seu ID**: coloque em
   `TELEGRAM_USUARIOS_PERMITIDOS` no `.env` e reinicie o bot, para ninguém mais mexer no seu estoque.

> Na primeira mensagem de áudio o Whisper baixa o modelo de transcrição (~500 MB para `small`).
> Se o PC for fraco, use `WHISPER_MODELO=base`.

## Escolher a IA

No `.env`, cada tarefa tem sua IA: `IA_TEXTO` (texto e áudio transcrito) e `IA_FOTO` (contagem por foto).

| Combinação | `.env` | Custo | Observação |
|---|---|---|---|
| Tudo Ollama | `IA_TEXTO=ollama` `IA_FOTO=ollama` | Grátis | Foto mais lenta e erra contagens grandes |
| Tudo Claude | `IA_TEXTO=claude` `IA_FOTO=claude` | Pago por mensagem | Mais preciso e rápido |
| Misto | `IA_TEXTO=ollama` `IA_FOTO=claude` | Paga só as fotos | Bom equilíbrio |

Os modelos do Ollama ficam em `OLLAMA_MODELO_TEXTO` e `OLLAMA_MODELO_FOTO` (padrão `gemma3:4b`, que entende texto e imagem).
Para guardar os modelos em outra pasta, defina a variável de ambiente `OLLAMA_MODELS` (ex.: `D:\Modelos`) e reinicie o Ollama.
O Ollama precisa estar aberto enquanto o bot roda.

## Como usar

| Você manda | O bot propõe |
|---|---|
| “Chegaram 24 Coca lata e 2 pacotes de arroz” | ➕ Entrada 24 un Coca-Cola lata 350ml, ➕ 2 pct Arroz 5kg |
| 🎤 “vendi três caixas de leite” | ➖ Saída 3 cx Leite integral 1L |
| 📷 foto da prateleira de água | 🔄 Contagem: Água mineral 500ml → 18 un (“3 fileiras de 6”) |
| 📷 foto com legenda “saída” | ➖ Saída com a quantidade contada |
| “Tem 7 feijão” | 🔄 Contagem: define o saldo em 7 |

Depois, os botões:
- **✅ Confirmar**: grava. Antes ele confere se tem estoque suficiente para a saída.
- **🔁 Trocar tipo**: alterna entre entrada → saída → contagem.
- **✏️ Corrigir**: você manda “são 15, não 12” (texto ou áudio) e ele refaz.
- **❌ Cancelar**: não grava nada.

Produto que não existe aparece com 🆕 e só é cadastrado se você confirmar.

Comandos: `/estoque`, `/baixo` (abaixo do mínimo), `/relatorio`, `/cancelar`.

## Painel

- **Dashboard**: totais, gráfico de entradas × saídas (30 dias), produtos para repor, últimas movimentações e mais vendidos.
- **Produtos**: cadastrar, editar, definir estoque mínimo, movimentar à mão, importar CSV.
- **Relatório**: filtro por período, resumo por produto, histórico completo com quem fez e por qual meio
  (texto/áudio/foto/painel), exportar CSV (abre no Excel) e imprimir / salvar em PDF.

## Banco de dados

O estoque fica num único arquivo SQLite, o `estoque.db`, na pasta do projeto. Ele é criado sozinho na
primeira vez que o bot ou o painel abrem.

### Tabelas

**`produtos`**: um registro por produto.

| Coluna | Tipo | O que é |
|---|---|---|
| `id` | inteiro | Número do produto (automático) |
| `nome` | texto | Nome como aparece no bot e no painel |
| `nome_busca` | texto, único | Nome em minúsculas e sem acento, usado para achar o produto. Não pode repetir |
| `unidade` | texto | `un`, `kg`, `cx`, `pct`... |
| `quantidade` | número | Saldo atual |
| `estoque_minimo` | número | Abaixo disso o produto aparece em "Repor" |
| `categoria` | texto | Livre (ex.: Bebidas) |
| `criado_em` | texto | Data e hora do cadastro |

**`movimentacoes`**: o histórico; cada entrada, saída ou ajuste vira uma linha.

| Coluna | Tipo | O que é |
|---|---|---|
| `id` | inteiro | Número da movimentação (automático) |
| `produto_id` | inteiro | Produto movimentado (`produtos.id`) |
| `tipo` | texto | `entrada`, `saida` ou `ajuste` (ajuste = contagem que define o saldo) |
| `quantidade` | número | Quanto entrou, saiu ou o valor da contagem |
| `saldo_apos` | número | Saldo do produto logo depois dessa movimentação |
| `origem` | texto | Por onde veio: `texto`, `audio`, `foto`, `painel`... |
| `usuario` | texto | Quem fez |
| `observacao` | texto | A mensagem original ou uma nota |
| `criado_em` | texto | Data e hora |

### Mudar os dados (produtos, saldos, nomes)

Use o próprio sistema sempre que der, porque ele mantém o histórico certo:

- **Painel → Produtos**: cadastrar, renomear, mudar unidade, mínimo e categoria, excluir, ou movimentar à mão.
- **Importar CSV** (Painel → Produtos): para cadastrar muitos produtos de uma vez. Só `nome` é obrigatório;
  aceita `,` ou `;` como separador. Veja `produtos_exemplo.csv`:
  ```
  nome;unidade;quantidade;estoque_minimo;categoria
  Arroz 5kg;pct;10;3;Mercearia
  ```
  Produtos que já existem (mesmo nome) são ignorados.
- **Corrigir um saldo**: mande pelo bot "contei 15 arroz" ou use **Movimentar → "= Definir saldo"** no painel. Isso grava
  um `ajuste` no histórico, em vez de sumir com a diferença.

Para mexer direto no arquivo, use um programa como o **[DB Browser for SQLite](https://sqlitebrowser.org/)**
(grátis): abra o `estoque.db`, aba **Browse Data**, edite e clique em **Write Changes**. Cuidados:

- **Pare o bot e o painel antes** e faça uma cópia do `estoque.db`.
- Se mudar o `nome` de um produto por fora, mude também o `nome_busca` (minúsculas e sem acento), senão o bot
  não acha o produto. Pelo painel isso é automático.
- Mudar a `quantidade` direto não gera histórico, e o relatório deixa de bater com o saldo. Prefira um ajuste.

### Usar outro arquivo de banco

No `.env`, aponte para outro arquivo (ele é criado vazio se não existir):

```
DB_PATH=D:\estoques\loja2.db
```

Assim dá para ter um banco por loja, ou um de teste, trocando só essa linha e reiniciando o bot e o painel.
**Backup:** é só copiar o arquivo `.db` com o bot e o painel parados.

### Mudar as tabelas (adicionar uma coluna)

A estrutura está em `ESQUEMA`, no topo de `estoque/db.py`. O `CREATE TABLE IF NOT EXISTS` só vale para
bancos novos: num banco que já existe, a coluna nova precisa ser adicionada com `ALTER TABLE`.
Exemplo para guardar o **preço** de cada produto:

1. Em `estoque/db.py`, acrescente a coluna em `ESQUEMA` (para bancos novos):
   ```sql
   preco           REAL NOT NULL DEFAULT 0,
   ```
2. Ainda em `estoque/db.py`, faça o `iniciar()` adicionar a coluna nos bancos que já existem:
   ```python
   def iniciar():
       with conexao() as con:
           con.executescript(ESQUEMA)
           colunas = {c[1] for c in con.execute("PRAGMA table_info(produtos)")}
           if "preco" not in colunas:
               con.execute("ALTER TABLE produtos ADD COLUMN preco REAL NOT NULL DEFAULT 0")
   ```
3. Inclua `preco` em `criar_produto()` e `atualizar_produto()` (no mesmo arquivo).
4. Para aparecer no painel: no formulário e na tabela de `templates/produtos.html`, e em `painel.py`, nas
   funções `produto_novo` e `produto_editar`, que leem o formulário (`f.get("preco")`).
5. Reinicie o bot e o painel. A coluna é criada sozinha, e os dados antigos continuam lá.

Não precisa mexer na IA: o bot só lê e grava `nome`, `unidade` e `quantidade`. Uma coluna nova só aparece
onde você colocar.

## Arquivos

| Arquivo | O que faz |
|---|---|
| `bot.py` | Bot do Telegram |
| `painel.py` + `templates/` | Painel web |
| `estoque/db.py` | Banco SQLite (`estoque.db`) |
| `estoque/ia.py` | Análise com Ollama ou Claude (texto e foto) |
| `estoque/audio.py` | Transcrição de áudio (faster-whisper, local) |

**Custo:** com Ollama é tudo grátis. Com Claude (`claude-opus-5-5`), cada mensagem é uma chamada paga, e foto custa um pouco mais que texto.
A transcrição de áudio é sempre gratuita (roda no seu computador).

## Licença

[MIT](LICENSE): pode usar, modificar e distribuir, inclusive comercialmente, mantendo o aviso de copyright.
