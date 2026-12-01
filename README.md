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

## Arquivos

| Arquivo | O que faz |
|---|---|
| `bot.py` | Bot do Telegram |
| `painel.py` + `templates/` | Painel web |
| `estoque/db.py` | Banco SQLite (`estoque.db`) |
| `estoque/ia.py` | Análise com Ollama ou Claude (texto e foto) |
| `estoque/audio.py` | Transcrição de áudio (faster-whisper, local) |

**Backup:** é só copiar o arquivo `estoque.db`.

**Custo:** com Ollama é tudo grátis. Com Claude (`claude-opus-5-5`), cada mensagem é uma chamada paga, e foto custa um pouco mais que texto.
A transcrição de áudio é sempre gratuita (roda no seu computador).

## Licença

[MIT](LICENSE): pode usar, modificar e distribuir, inclusive comercialmente, mantendo o aviso de copyright.
