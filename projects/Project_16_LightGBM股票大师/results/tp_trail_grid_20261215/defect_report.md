# P16 出场腿网格 v1.1 修复与闸门通过记录（2026-12-15）

v1 的两处实现缺陷已修，`run_pool` 改为按段内 `dseg` 分组重放；EOS 改回旧 stop-grid 的 open 价格口径；`simulate` 使用传入 `top` 并断言与 `H.TOP` 一致；`run_anchor` 后恢复 grid 口径 `H.TOP=3`，避免 TOP2 状态污染。

闸门 PASS：五段 O1 收益/笔数误差为 0；B0/A2-I1 逐笔 g2 337 / ens 687 / v1x 449 笔全部 `max_abs_diff=0.0`（atol 1e-9）。预注册 v1.0 未修改，未见新的实现缺陷；三池主网格与 `analysis.json` / `verdict.md` 已完整产出。详见 `anchor_trade_g2.json`、`anchor_trade_ens.json`、`anchor_trade_v1x.json`、`anchor_g2.json`。
