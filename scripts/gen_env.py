"""Print a .env with random secrets based on .env.example (used by `make env`)."""

import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
pw = {
    k: secrets.token_hex(20)
    for k in ("root", "app", "owner", "minio", "minio_access", "neo4j", "model", "redis", "mongo")
}
out = []
for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
    if line.startswith("CC_MYSQL_URL="):
        line = f"CC_MYSQL_URL=mysql+pymysql://consensus_app:{pw['app']}@127.0.0.1:3306/consensus"
    elif line.startswith("CC_MYSQL_OWNER_URL="):
        line = f"CC_MYSQL_OWNER_URL=mysql+pymysql://consensus_owner:{pw['owner']}@127.0.0.1:3306/consensus"
    elif line.startswith("MYSQL_ROOT_PASSWORD="):
        line = f"MYSQL_ROOT_PASSWORD={pw['root']}"
    elif line.startswith("MYSQL_APP_PASSWORD="):
        line = f"MYSQL_APP_PASSWORD={pw['app']}"
    elif line.startswith("MYSQL_OWNER_PASSWORD="):
        line = f"MYSQL_OWNER_PASSWORD={pw['owner']}"
    elif line.startswith("REDIS_PASSWORD="):
        line = f"REDIS_PASSWORD={pw['redis']}"
    elif line.startswith("CC_REDIS_URL="):
        line = f"CC_REDIS_URL=redis://:{pw['redis']}@127.0.0.1:6379/0"
    elif line.startswith("MONGO_PASSWORD="):
        line = f"MONGO_PASSWORD={pw['mongo']}"
    elif line.startswith("CC_MONGO_URL="):
        line = f"CC_MONGO_URL=mongodb://consensus:{pw['mongo']}@127.0.0.1:27017/?authSource=admin"
    elif line.startswith("CC_MINIO_ACCESS_KEY="):
        line = f"CC_MINIO_ACCESS_KEY={pw['minio_access']}"
    elif line.startswith("CC_MINIO_SECRET_KEY="):
        line = f"CC_MINIO_SECRET_KEY={pw['minio']}"
    elif line.startswith("CC_NEO4J_PASSWORD="):
        line = f"CC_NEO4J_PASSWORD={pw['neo4j']}"
    elif line.startswith("CC_JWT_SECRET="):
        line = f"CC_JWT_SECRET={secrets.token_urlsafe(48)}"
    elif line.startswith("CC_MODEL_SERVER_TOKEN="):
        line = f"CC_MODEL_SERVER_TOKEN={pw['model']}"
    out.append(line)
print("\n".join(out))
