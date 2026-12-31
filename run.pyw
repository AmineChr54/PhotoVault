import sys


def start():
    if "--classic" not in sys.argv:
        try:
            import webview  # noqa: F401
        except ImportError:
            pass  # window component not installed: the classic window has everything
        else:
            from photovault.web.window import main
            return main()
    from photovault.app import main
    main()


if __name__ == "__main__":
    start()
