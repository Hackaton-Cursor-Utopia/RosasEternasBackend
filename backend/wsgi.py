from app import create_app
from app.bootstrap import bootstrap_admin_user

app = create_app()
bootstrap_admin_user(app)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080, debug=True)

