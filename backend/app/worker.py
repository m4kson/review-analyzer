"""Run independently of Uvicorn with python -m app.worker."""

import argparse
import time

from sqlalchemy.exc import SQLAlchemyError

from app.db.connection import get_engine
from app.services.imports import Imports


def main():
    parser = argparse.ArgumentParser(description="Исполнитель импорта GitHub")
    parser.add_argument(
        "--once", action="store_true", help="Выполнить одно доступное задание и выйти"
    )
    args = parser.parse_args()
    jobs = Imports(get_engine())
    print("Исполнитель импорта GitHub запущен", flush=True)
    while True:
        try:
            worked = jobs.work_once()
        except SQLAlchemyError:
            print("Ошибка PostgreSQL. Проверьте подключение и миграции.", flush=True)
            if args.once:
                raise SystemExit(1) from None
            time.sleep(5)
            continue
        if args.once:
            return
        if not worked:
            time.sleep(1)


if __name__ == "__main__":
    main()
