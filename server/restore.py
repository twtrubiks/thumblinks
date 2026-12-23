"""還原每日備份，server 不用停：

python restore.py                             列出有哪些備份
python restore.py thumblinks-2026-12-22.db    還原這一份
"""

import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from store import Store


def restore(data: Path, name: str) -> Path:
    """還原 backups/ 裡的 [name]。現在的先另存一份（也可以再拿來還原），回傳它的路徑。"""
    folder = data / "backups"
    if name not in names(folder):
        raise FileNotFoundError(f"沒有這一份備份：{name}")
    count(folder / name)  # 壞掉的檔案在這裡就會丟錯，還沒動到現在的資料
    with closing(Store(data / "thumblinks.db")) as store:
        # 到微秒：同一秒還原兩次時，不能蓋掉上一次存的（也可能就是正要還原的這一份）
        saved = folder / f"before-restore-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
        store.backup(saved)
        store.replace_with(folder / name)
    return saved


def names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.glob("*.db"))


def count(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT count(*) FROM links WHERE deleted = 0").fetchone()[0]


def main(args: list[str]) -> str:
    data = Path(os.environ.get("THUMBLINKS_DATA", "data"))
    folder = data / "backups"
    if not args:
        return "\n".join(f"{name}  {count(folder / name)} 筆" for name in names(folder)) or "還沒有備份"
    saved = restore(data, args[0])
    return f"還原好了，現在有 {count(data / 'thumblinks.db')} 筆。還原前的存在 {saved.name}"


if __name__ == "__main__":
    try:
        print(main(sys.argv[1:]))
    except (OSError, sqlite3.Error) as e:
        sys.exit(f"沒有還原，資料沒動：{e}")
