import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
CODE = "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; import config; print(config.SECRET_KEY)"


def _importar_config(**extra):
    env = {k: v for k, v in os.environ.items() if k != "JWT_SECRET"}
    env.update(extra)
    return subprocess.run(
        [sys.executable, "-c", CODE], cwd=BACKEND, env=env,
        capture_output=True, text=True, timeout=60,
    )


@pytest.mark.parametrize("extra", [
    {},
    {"JWT_SECRET": ""},
    {"JWT_SECRET": "   "},
    {"JWT_SECRET": "your-secret-key-change-in-production"},
])
def test_sin_jwt_secret_valido_no_arranca(extra):
    r = _importar_config(**extra)
    assert r.returncode != 0
    assert "JWT_SECRET" in r.stderr


def test_con_jwt_secret_arranca_y_lo_usa_tal_cual():
    r = _importar_config(JWT_SECRET=" un-secreto-de-prueba ")
    assert r.returncode == 0, r.stderr
    assert r.stdout.rstrip("\n") == " un-secreto-de-prueba "
