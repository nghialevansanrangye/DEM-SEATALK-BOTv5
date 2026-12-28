"""One allowlist for HTTP serving, desktop packaging and offline smoke checks."""

PUBLIC_ASSETS = frozenset(
    {
        "index.html",
        "wms-connection.js",
        "wms-connection.css",
        "app.js",
        "settings.js",
        "sku-source.js",
        "style.css",
        "workbook.css",
        "product-editor.css",
        "editor-layout.css",
        "sources.css",
        "ledger-layout.css",
        "workspace.css",
        "workspace-design.css",
        "workspace-design.js",
        "schema.json",
        "rules.js",
        "monthly-ledger-ui.js",
        "drafts.js",
        "catalog.js",
        "inventory-grid.js",
        "inventory-editor.js",
        "history-qr.js",
        "cell-list-ui.js",
        "events.js",
        "products.js",
        "grid-navigation.js",
        "boot.js",
        "qc-state.js",
        "qc-mode.js",
        "chat-mode.js",
        "chat-mode.css",
        "app-settings.js",
        "ai-settings.js",
        "mail-settings.js",
        "autologin-settings.js",
        "app-settings.css",
        "qc-mode.css",
        "arriving-mode.js",
        "arriving-mode.css",
    }
)


def packaged_assets(root):
    """Fail the build if a required resource is missing instead of shipping it."""
    base = root / "dem_tool" / "public"
    missing = sorted(name for name in PUBLIC_ASSETS if not (base / name).is_file())
    if missing:
        raise FileNotFoundError("Missing workspace resources: " + ", ".join(missing))
    return [(str(base / name), (base / name).parent.relative_to(root).as_posix()) for name in sorted(PUBLIC_ASSETS)]
