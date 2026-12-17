import os
import re
import unicodedata
from typing import Optional, Tuple
from dotenv import load_dotenv

# Carrega backend/.env automaticamente em ambiente local (sem sobrescrever variáveis do Render/SO)
_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ENV_PATH = os.path.join(_BACKEND_DIR, ".env")
load_dotenv(dotenv_path=_ENV_PATH, override=False)

_PLACEHOLDER_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def normalize_provider_env_key(slug_or_name: Optional[str]) -> str:
    """
    Converte o slug ou nome do provedor em uma chave segura para variável de ambiente.
    Exemplos:
      'Authomix' -> 'AUTHOMIX'
      'Bastos Juntas' -> 'BASTOS_JUNTAS'
      'COFAP ' -> 'COFAP'
    """
    if not slug_or_name:
        return ""
    normalized = unicodedata.normalize("NFKD", str(slug_or_name))
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    key = re.sub(r"[^A-Za-z0-9]+", "_", ascii_only).strip("_").upper()
    return key


def resolve_env_placeholder(
    value: Optional[str], provider_name: str = "", missing_out: Optional[list] = None
) -> Optional[str]:
    """
    Resolve referências no formato ${NOME_VARIAVEL} usando variáveis de ambiente.
    Se o valor não contiver placeholder, retorna o texto original (com .strip()).
    """
    if value is None:
        return None

    text = str(value).strip()
    if not text or "${" not in text:
        return text

    missing_vars = []

    def _replace(match: re.Match) -> str:
        var_name = match.group(1)
        env_val = os.getenv(var_name)
        if env_val is None or env_val.strip() == "":
            missing_vars.append(var_name)
            return ""
        return env_val.strip()

    resolved = _PLACEHOLDER_PATTERN.sub(_replace, text).strip()

    if missing_vars:
        if missing_out is not None:
            for v in missing_vars:
                if v not in missing_out:
                    missing_out.append(v)
        label = f"[{provider_name}] " if provider_name else ""
        print(
            f"[Credentials] {label}AVISO: Variável(is) de ambiente não definida(s): {', '.join(missing_vars)}. "
            f"Configure no painel Environment do Render (ou em backend/.env no ambiente local)."
        )

    return resolved


def resolve_provider_credentials(
    config_model, missing_out: Optional[list] = None
) -> Tuple[Optional[str], Optional[str]]:
    """
    Resolve username e password de qualquer provedor com 3 níveis de prioridade:
      1. Override individual no ambiente: PROV_<SLUG>_USERNAME / PROV_<SLUG>_PASSWORD
      2. Placeholder explícito no campo do banco/seed: ${FRAGA_EMAIL} / ${FRAGA_PASSWORD}
      3. Valor literal salvo no banco (retrocompatibilidade e testes no Playground)
    """
    provider_name = getattr(config_model, "nome", "") or ""
    slug_source = getattr(config_model, "slug", None) or provider_name
    slug_key = normalize_provider_env_key(slug_source)

    raw_user = getattr(config_model, "username", None)
    raw_pass = getattr(config_model, "password", None)

    env_override_user = os.getenv(f"PROV_{slug_key}_USERNAME") if slug_key else None
    env_override_pass = os.getenv(f"PROV_{slug_key}_PASSWORD") if slug_key else None

    if env_override_user and env_override_user.strip():
        resolved_user = env_override_user.strip()
    else:
        resolved_user = resolve_env_placeholder(raw_user, provider_name, missing_out=missing_out)

    if env_override_pass and env_override_pass.strip():
        resolved_pass = env_override_pass.strip()
    else:
        resolved_pass = resolve_env_placeholder(raw_pass, provider_name, missing_out=missing_out)

    return resolved_user, resolved_pass
