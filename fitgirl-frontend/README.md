# FitGirl Repacks Frontend - Docker Setup

## Quick Start

```bash
# Build and run with Docker Compose
docker-compose up --build

# Or run in detached mode
docker-compose up -d --build
```

The application will be available at: http://localhost:8080

## Structure

- `backend/` - Flask backend API
  - `Dockerfile` - Backend container definition
  - `app.py` - Main Flask application
  - `requirements.txt` - Python dependencies
  - `downloads/` - Directory for downloaded files (persisted via volume)
  
- `frontend/` - Static HTML/CSS/JS frontend
  - `index.html` - Multi-panel UI

- `docker-compose.yml` - Docker Compose configuration

## Features

- **Multi-panel layout**: Categories (left), Games grid (center), Details panel (right)
- **Database caching**: Categories and posts stored in SQLite for fast loading
- **Background downloads**: Downloads fuckingfast.co links in background threads
- **Progress tracking**: Real-time download status updates
- **Auto-refresh**: Fetches fresh data when viewing individual titles

## Volumes

- `db_data`: Persists the SQLite database between restarts
- `downloads_data`: Persists downloaded files

## Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `DATABASE_PATH` | Path to SQLite database | `/app/db_data/fitgirl.db` |
| `DOWNLOADS_DIR` | Directory for downloads | `/app/downloads` |

## Commands

```bash
# View logs
docker-compose logs -f

# Stop the application
docker-compose down

# Rebuild without cache
docker-compose build --no-cache

# Access shell inside container
docker-compose exec app bash
```

## Notes

- First startup may take longer as it fetches initial data from fitgirl-repacks.site
- Downloaded files are stored in the `downloads_data` volume
- The database is automatically populated on first run
