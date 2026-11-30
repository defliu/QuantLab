# 测试入口（B5）

## 一条命令

```bash
python -m pytest
```

默认跑 `tests/` 下全部未标 `slow` / `integration` 的用例（无网络、无 QMT、
不写生产账本 / `data/real` / `results/qmt_nightly` / QMT 目录），
`slow` / `integration` 默认排除。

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

## 核心实盘链路默认门禁

以下包装把 P16 既有 standalone 回归接入默认 `pytest`，源文件保留为单一事实源：

| 包装文件 | 源用例 | 默认门禁用例 |
|---|---|---|
| `test_p16_rebalance_sell_priority.py` | `research/tests/test_rebalance_sell_priority.py` | 1 个门禁（内部 18 例 / 58 断言，子进程保序） |
| `test_p16_g2_state_machine.py` | `research/tests/test_g2_state_machine.py` | 21 |
| `test_p16_ens_state_machine.py` | `research/tests/test_ens_state_machine.py` | 21 |
| `test_p16_v13_state_machine.py` | `research/tests/test_v13_state_machine.py` | 12 |
| `test_p16_zero_price_sell_fifo.py` | `research/tests/test_zero_price_sell_fifo.py` | 8 |
| `test_p16_reconcile_scripts.py` | `_test_reconcile_g2_live.py` / `_test_reconcile_render.py` | 2（各覆盖整套对账断言） |
| `test_capital_base_consistency.py` | `scripts/_test_capital_base_consistency.py` | 17（真实仓库四路一致性属本机 integration，不纳入） |
| `test_data_gpsj_reader.py` | `data/test_gpsj_reader.py` | 2（duckdb 缺失时行为测试显式 skip；astock 对拍不纳入） |
| `test_qmt_order.py` | `broker/qmt_order.py` 桩测试 | 34 |

隔离口径：策略源码在内存中 exec；G2/ENS 桥目录常量改指 `tmp_path`；G2 状态机
显式关闭 hub 成交回报（`SIGNAL_ENABLED=False` 并桩掉 `_post_fills`），默认门禁零网络。
对账/卖出风控套件在子进程运行，`TMP` / `TEMP` / `TMPDIR` 全部指向 `tmp_path`。
`qmt_order` 测试只 mock 全局 `passorder`，不 import xtquant、不连 QMT。
