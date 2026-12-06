from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("MAS_DATA_DIR", ROOT / "data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
PORT = int(os.environ.get("MAS_PORT", "8877"))
VERSION = "1.0.0"


class DomainError(Exception):
    def __init__(self, message, code=422):
        self.message, self.code = message, code
        super().__init__(message)


class CallTokenBudgetExceeded(DomainError):
    """The next request was refused locally before submission to a provider."""
