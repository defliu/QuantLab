# P16 出场腿 TP / TRAIL 网格 · 修后峰值口径重跑

> 生成 2026-12-16T01:50:58｜合并口径：峰值持久化日线映射 + suspend 空串缺陷修正
> 预注册臂/阈值/判据/Holm 不变；PASS 只进入另立预注册的纸面前向。

## 一、判定

| 池 | 臂 | 家族 | 判定 | 未过项 |
|---|---|---|---|---|
| g2 | B0 | LIVE | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| g2 | T0 | Q1 | **INCONCLUSIVE** | 幅度、显著性、一致性、Holm多重比较 |
| g2 | T10 | Q1 | **DESCRIPTIVE** | — |
| g2 | T12 | Q1 | **DESCRIPTIVE** | — |
| g2 | T20 | Q1 | **INCONCLUSIVE** | 幅度、显著性、一致性、Holm多重比较 |
| g2 | T25 | Q1 | **INCONCLUSIVE** | 幅度、显著性、一致性、Holm多重比较、方向一致 |
| g2 | X_OFF | Q2 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、Holm多重比较、方向一致 |
| g2 | X_a5d5 | Q2 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、成本稳健、Holm多重比较 |
| g2 | X_a5d8 | Q2 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、成本稳健、Holm多重比较 |
| g2 | X_a5d10 | Q2 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、Holm多重比较 |
| g2 | X_a8d5 | Q2 | **DESCRIPTIVE** | — |
| g2 | X_a8d10 | Q2 | **DESCRIPTIVE** | — |
| g2 | X_a12d5 | Q2 | **INCONCLUSIVE** | 幅度、一致性、Holm多重比较 |
| g2 | X_a12d8 | Q2 | **INCONCLUSIVE** | 幅度、回撤守卫、一致性、Holm多重比较 |
| g2 | X_a12d10 | Q2 | **INCONCLUSIVE** | 幅度、回撤守卫、一致性、Holm多重比较 |
| g2 | F_LIVE | Q3 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| g2 | S_50 | Q4 | **DESCRIPTIVE** | — |
| ens | B0 | LIVE | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| ens | T0 | Q1 | **INCONCLUSIVE** | 幅度、显著性、成本稳健、Holm多重比较 |
| ens | T10 | Q1 | **DESCRIPTIVE** | — |
| ens | T12 | Q1 | **DESCRIPTIVE** | — |
| ens | T20 | Q1 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| ens | T25 | Q1 | **INCONCLUSIVE** | 幅度、显著性、成本稳健、Holm多重比较 |
| ens | X_OFF | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、Holm多重比较、方向一致 |
| ens | X_a5d5 | Q2 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、成本稳健、Holm多重比较 |
| ens | X_a5d8 | Q2 | **INCONCLUSIVE** | 幅度、显著性、成本稳健、Holm多重比较 |
| ens | X_a5d10 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| ens | X_a8d5 | Q2 | **DESCRIPTIVE** | — |
| ens | X_a8d10 | Q2 | **DESCRIPTIVE** | — |
| ens | X_a12d5 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较、方向一致 |
| ens | X_a12d8 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| ens | X_a12d10 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| ens | F_LIVE | Q3 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| ens | S_50 | Q4 | **DESCRIPTIVE** | — |
| v1x | B0 | LIVE | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| v1x | T0 | Q1 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、成本稳健、Holm多重比较 |
| v1x | T10 | Q1 | **DESCRIPTIVE** | — |
| v1x | T12 | Q1 | **DESCRIPTIVE** | — |
| v1x | T20 | Q1 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、成本稳健、Holm多重比较、方向一致 |
| v1x | T25 | Q1 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、成本稳健、Holm多重比较、方向一致 |
| v1x | X_OFF | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较、方向一致 |
| v1x | X_a5d5 | Q2 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、成本稳健、Holm多重比较、方向一致 |
| v1x | X_a5d8 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| v1x | X_a5d10 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| v1x | X_a8d5 | Q2 | **DESCRIPTIVE** | — |
| v1x | X_a8d10 | Q2 | **DESCRIPTIVE** | — |
| v1x | X_a12d5 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较 |
| v1x | X_a12d8 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较、方向一致 |
| v1x | X_a12d10 | Q2 | **INCONCLUSIVE** | 幅度、显著性、一致性、成本稳健、Holm多重比较、方向一致 |
| v1x | F_LIVE | Q3 | **INCONCLUSIVE** | 幅度、显著性、回撤守卫、一致性、成本稳健、Holm多重比较 |
| v1x | S_50 | Q4 | **DESCRIPTIVE** | — |

## 二、口径

- 峰值从 T+1 开盘买入价起步；出场先用前一日已确认 peak。
- age>=2 且非一字跌停的当日 high 仅在收盘后并入，供下一交易日使用。
- `suspend_next == ''` 视为不停牌；旧锚点代码与结果未改写。
- 所有差均相对本次修正后的新 B0，不与旧网格跨基线相减。
- test 5 段已被历史研究使用，不是干净 OOS。
