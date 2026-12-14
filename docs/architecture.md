civicsamadhaan/
│
├── app/
│   ├── main.py
│   │
│   ├── api/
│   │   └── v1/
│   │       ├── router.py
│   │       └── health.py
│   │
│   ├── core/
│   │   ├── config.py
│   │   ├── exceptions.py
│   │   └── logging.py
│   │
│   ├── db/
│   │   ├── base.py
│   │   └── session.py
│   │
│   └── modules/
│       ├── users/
│       ├── grievances/
│       └── departments/
│
├── alembic/
│   └── versions/
│
├── tests/
│   ├── api/
│   └── conftest.py
│
├── docs/
│
├── .env.example
├── .gitignore
├── alembic.ini
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
└── README.md