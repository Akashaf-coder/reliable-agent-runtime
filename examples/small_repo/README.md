# small_repo

用于 M1 演示与 benchmark 的最小仓库。

配置加载在 `app/config.py` 的 `load_config()`，覆盖顺序是
默认值 → `config.toml` → 环境变量（`APP_*`）。
