# Calcolatore tasse P.IVA ordinaria

App web con login GitHub, salvataggio dello scenario per utente in SQLite e container Docker.

## Configurazione GitHub OAuth

1. Crea una OAuth App su GitHub.
2. Imposta `Homepage URL` a `http://localhost:8000`.
3. Imposta `Authorization callback URL` a `http://localhost:8000/auth/github/callback`.
4. Copia `.env.example` in `.env` e compila `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` e `SECRET_KEY`.

## Avvio con Docker Compose

```bash
docker compose up -d
```

L'app risponde su `http://localhost:8000`.

Il database SQLite viene scritto in `/data/app.sqlite3` dentro il container e persistito dal volume Docker Compose `piva_sqlite_data`.

Il compose usa di default l'immagine `ghcr.io/dnviti/calcolatore-ordinario-tasse:main`. Per una build locale usa:

```bash
docker build -t calcolatore-ordinario-tasse .
APP_IMAGE=calcolatore-ordinario-tasse docker compose up
```

## Avvio locale senza Docker

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export APP_BASE_URL=http://localhost:8000
export GITHUB_CLIENT_ID=...
export GITHUB_CLIENT_SECRET=...
export SECRET_KEY=...
python app.py
```

## Container in GitHub Actions

La workflow `.github/workflows/container.yml` compila il container su pull request e lo pubblica su GitHub Container Registry (`ghcr.io/<owner>/<repo>`) sui push a `main` o `master`.
