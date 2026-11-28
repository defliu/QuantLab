# 测试入口（B5）

## 一条命令

```bash
python -m pytest
```

默认只跑 `smoke`（快速、无网络、不写运行态），`slow` / `integration` 默认排除。

## 常用命令

```bash
python -m pytest -m smoke                 # 只跑冒烟
python -m pytest -m integration           # 只跑集成（P16 旧脚本默认仍跳过）
python -m pytest -m "not slow"            # 排除慢测
python -m pytest tests/test_smoke.py -v   # 指定文件
```

## P16 既有 `_test_*.py`

这些脚本按 standalone 风格输出 OK/FAIL，已由 `tests/test_p16_legacy_scripts.py`
统一收集为 `integration + slow`，默认不跑。显式开启：

```powershell
$env:P16_LEGACY_TESTS = "1"
D:\Python311\python.exe -m pytest -m integration
```

## 依赖

```bash
python -m pip install -r requirements-dev.txt
```

注意：`D:\Python311` 是 uv 管理的 CPython，带 `EXTERNALLY-MANAGED` 标记，
直接 `pip install` 会被 PEP 668 拒绝。需要先建带系统包的 venv：

```powershell
python -m venv --system-site-packages $env:TEMP\qlab-b5-venv
& $env:TEMP\qlab-b5-venv\Scripts\python.exe -m pip install -r requirements-dev.txt
& $env:TEMP\qlab-b5-venv\Scripts\python.exe -m pytest
```

## 标记约定

- `smoke`：秒级、无副作用，提交前必跑。
- `slow`：单次 > 30s 或全量扫描。
- `integration`：依赖外部数据 / QMT 运行态 / 会写临时或真实目录，默认排除。
