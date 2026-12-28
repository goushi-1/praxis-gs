"""Compatibility entry point for a pre-rename checkout completing an update."""
if __name__ == "__main__":
    from artifex import main
    print("The Worldcraft skill is now gs-artifex. Use artifex.py for future commands.")
    try:
        main()
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Artifex: {exc}") from exc
