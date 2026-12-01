"""Configuração lida do arquivo .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
# IDs de usuários do Telegram autorizados, separados por vírgula. Vazio = qualquer um.
USUARIOS_PERMITIDOS = {
    int(x) for x in os.getenv("TELEGRAM_USUARIOS_PERMITIDOS", "").replace(" ", "").split(",") if x
}
DB_PATH = Path(os.getenv("DB_PATH", RAIZ / "estoque.db"))
MODELO_CLAUDE = os.getenv("MODELO_CLAUDE", "claude-opus-5-5")

# Qual IA usar em cada tarefa: "claude" ou "ollama"
IA_TEXTO = os.getenv("IA_TEXTO", "ollama").strip().lower()  # mensagens de texto e áudio transcrito
IA_FOTO = os.getenv("IA_FOTO", "ollama").strip().lower()    # fotos (contagem)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODELO_TEXTO = os.getenv("OLLAMA_MODELO_TEXTO", "gemma3:4b")
OLLAMA_MODELO_FOTO = os.getenv("OLLAMA_MODELO_FOTO", "gemma3:4b")
WHISPER_MODELO = os.getenv("WHISPER_MODELO", "small")
PAINEL_PORTA = int(os.getenv("PAINEL_PORTA", "5000"))
PAINEL_SENHA = os.getenv("PAINEL_SENHA", "")
