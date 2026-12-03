# erp44 Sales & Logistics — API (backend)

The API of ApoCorp erp44 Sales & Logistics (the soft-serve mix client's ERP): Django 5.2 + Django REST Framework +
PostgreSQL. The web app is the other repository, **FMCG-ERP-frontend**.

## Folders

Clone both repositories side by side, named `frontend` and `backend`:

```powershell
git clone https://github.com/Apocorptech/FMCG-ERP-frontend.git frontend
git clone https://github.com/Apocorptech/FMCG-ERP-backend.git backend
```

## Run it on a PC

Needs Python 3.12 and PostgreSQL 16. In this folder:

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
copy .env.example .env
```

Fill in `.env` (database login, `DEBUG=1` on a PC, a long random `SECRET_KEY`). `.env` is never pushed. Then:

```powershell
.\venv\Scripts\python.exe manage.py migrate
.\venv\Scripts\python.exe manage.py seed_demo
.\venv\Scripts\python.exe manage.py runserver 127.0.0.1:8014
```

## Checks

```powershell
.\venv\Scripts\python.exe manage.py test --noinput
```

The browser check (every screen in a hidden Microsoft Edge, needs `../frontend` and Playwright):
`.\venv\Scripts\python.exe manage.py test e2e -p "e2e_*.py" --noinput`.

## Deploying

`Dockerfile` → `start-server.sh` (migrations + Gunicorn on :8000, health check `/api/health/`). Server settings:
`.env.example` (secrets from AWS Secrets Manager, never in the repository). `.github/workflows/deploy-backend.yml` runs
the checks and tests, then builds and deploys the image, on every push to **main** only (pushes to other branches deploy
nothing). One-time setup: "erp44 Sales & Logistics - AWS Handover.docx".

## Branches

`furqan` and `hanif`: one working branch each. Changes reach `main` (and so the live server) through a pull request.
