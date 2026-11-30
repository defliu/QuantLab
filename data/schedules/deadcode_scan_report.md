# 死代码静态扫描报告（T-20260919-002 防线A）

- 扫描日期：2026-11-30 14:31:14
- 扫描文件数：398
- 解析失败文件数：0
- 存量基线：config/deadcode_baseline.json，7 条
- 已登记基线命中：15 条（不计数）
- 新增命中：0 条（P1 0 / P2 0）

## 结果：无新增命中（PASS）
## 已登记基线（不计数，15 条）
- `projects/Project_16_LightGBM股票大师/versions/G2-V1.0_20260908/deploy_predict_g2.py:92` [P1] 列 `main_net`（建列 L92，判断 L97）
- `projects/Project_16_LightGBM股票大师/versions/G2-V1.0_20260908/deploy_predict_g2.py:92` [P1] 列 `industry_pct`（建列 L92，判断 L99）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_融合验证/deploy_predict_g2.py:101` [P1] 列 `main_net`（建列 L101，判断 L106）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_融合验证/deploy_predict_g2.py:101` [P1] 列 `industry_pct`（建列 L101，判断 L108）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_融合验证/deploy_predict_g2.py:215` [P1] 列 `main_net`（建列 L215，判断 L218）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_融合验证/deploy_predict_g2.py:215` [P1] 列 `industry_pct`（建列 L215，判断 L220）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_融合验证/deploy_predict_g2.py:258` [P1] 列 `main_net`（建列 L258，判断 L261）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_融合验证/deploy_predict_g2.py:258` [P1] 列 `industry_pct`（建列 L258，判断 L263）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_门禁升级_纸面AB/deploy_predict_g2.py:98` [P1] 列 `main_net`（建列 L98，判断 L103）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_门禁升级_纸面AB/deploy_predict_g2.py:98` [P1] 列 `industry_pct`（建列 L98，判断 L105）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_门禁升级_纸面AB/deploy_predict_g2.py:212` [P1] 列 `main_net`（建列 L212，判断 L215）
- `projects/Project_16_LightGBM股票大师/versions/V20260909_门禁升级_纸面AB/deploy_predict_g2.py:212` [P1] 列 `industry_pct`（建列 L212，判断 L217）
- `broker/qmt_builder.py:204` [P2] 变量 `order_id`
- `broker/qmt_builder.py:332` [P2] 变量 `order_id`
- `broker/qmt_builder.py:357` [P2] 变量 `order_id`
