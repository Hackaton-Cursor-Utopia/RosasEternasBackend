import sys
from pathlib import Path

# Asegurar que la carpeta backend esté en el sys.path
backend_dir = Path(__file__).resolve().parent / "backend"
sys.path.insert(0, str(backend_dir))

from app import create_app
from app.bootstrap import bootstrap_admin_user

app = create_app()
bootstrap_admin_user(app)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080, debug=True)
