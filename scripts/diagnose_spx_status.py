"""Read-only SPX diagnostic; never prints credentials or raw responses."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot.handover_spx import query
from dem_bot.spx_session import SpxError

if __name__ == "__main__":
    try:
        print(query(Path(__file__).resolve().parents[1], sys.argv[1:]))
    except SpxError as error:
        print(str(error))
