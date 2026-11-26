from app import create_app
from app.bootstrap import bootstrap_admin_user

app = create_app()
bootstrap_admin_user(app)
