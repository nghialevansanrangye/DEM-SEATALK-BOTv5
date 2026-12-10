"""Launch the Windows bot using direct WMS HTTP sessions."""

from dem_bot.desktop import main

if __name__ == "__main__":
    import sys

    if len(sys.argv) == 3 and sys.argv[1] == "--self-check":
        from dem_bot.self_check import run

        run(sys.argv[2])
    else:
        main()
