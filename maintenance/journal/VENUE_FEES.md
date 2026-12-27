# 跨平台成交映射与独立费用结单

从仓库根目录用 Python 3.12 标准库执行。三套模板均为虚构的固定模拟格式。无需网络、API 密钥、账户或模型。生成到新目录，打开 `venue-demo/index.html` 切换场景，移动时复制整个目录。

```sh
python3.12 -BS -m maintenance.journal.examples.venue_trial venue-demo
```

## 与当前组合一起验收

在仓库根目录用 Python 3.12 标准库生成到新目录，之后可重复只读核对。

```sh
python3.12 -BS -m maintenance.journal.examples.combined_venue combined
python3.12 -BS -m maintenance.journal.examples.combined_venue combined --verify
```

打开 `combined/index.html`，按平台和编号选择四个场景中的任意一笔。成交行和结单行分别链接到原文、物理行号与换算值，点击原行的返回链接可回到同一笔核对。三个平台重复使用 T1 和 T2，North 结单的顺序还与成交相反。例如正常场景的 North T1 对应成交第 2 行、结单第 3 行和标准记录 2。

- 正常场景中，两家券商的标准 CSV 分别进入[逐单绩效](LOCAL_TRADES.md)复算。各自声明期初空仓，按 UTC 在 2026 年 1 月末截止。两份 `venues/index/*.cycles.json` 记录逐笔费用、开平仓和 FIFO 分费，按标准记录号和成交编号关联 `venues/index.json` 的 lineage 与双侧原行。现货不进入股票回放。其余三场景均不生成标准股票 CSV 或回放。
- [原组合简报](TRADER_BRIEF.md)独立保存在 `brief/`。本组模拟导出没有提供与原简报的策略分配关系，不据相同账户代号、标的或成交编号拼接持仓、归因或修改偏好。
- 复算先核对原组合，再从固定模板重建四组演练。原始输入副本 23 份、费用结果 4 份和标准 CSV 2 份按原演练摘要核对，连同对照页、四页明细、两份回放和原组合 60 个固定文件，共 96 个文件。缺少、替换或额外添加费用目录文件均拒绝通过。复算成功返回 0，校验异常返回 2。复算成功表示结果与固定样例一致，含预期的差异和待核记录。原组合附带的独立运行演练包含本机数据库和模拟角色材料，整目录请留在本机。

## 复核单个平台

```sh
python3.12 -BS -m maintenance.journal.venue_fees harbor \
  maintenance/journal/examples/venue_fees/harbor.csv \
  --statement maintenance/journal/examples/venue_fees/harbor.fees.csv \
  --account demo --month 2026-01 --output harbor-check
```

选择 north、harbor 或 orbit。每次只核对同一平台、账户代号和 UTC 自然月。省略 --statement 会生成缺证报告。指定的文件无法读取、参数错误或目录已存在时退出码为 2。费用通过返回 0，有差异或证据不足返回 1。报告文件为 index.html 和 result.json。输入文件只读，保留 UTF-8 原文和摘要。报告含账户代号和原始行，须在本机私有目录保管。

## 三个模拟合同

| 模板 | 成交身份、时间和方向 | 数量、毛额与费用 |
| --- | --- | --- |
| North · 股票 | Account、Fill ID、Time UTC，B/S | Shares × Fill Price = Gross，Total Fees 为全部费用，USD |
| Harbor · 股票 | 资金账户、成交编号，固定 UTC+8 转 UTC，买入/卖出 | 成交数量 × 成交价 = 成交毛额。模拟合同规定费用为佣金加场地费，任一缺失均待核 |
| Orbit · 现货 | wallet、trade_id、executed_at 以 Z 结尾，BUY/SELL | base_size × rate = quote_value，报价为 USD。fee_change 为费用导致的余额变动，取反得到成本。fee_asset 为基础币或报价币 |

按列名精确映射，允许列顺序变化。缺字段、空值、重复表头、错列、未知方向、无效时间或数量毛额不符均阻断。额外列留在原行并标明未参与计算。费用正数表示成本，负数表示返佣。同一笔只支持一个费用币种，按原币分组，不换汇。输入十进制数最多 24 位整数、18 位小数，使用精确分数比较，无容差。具体列名和转换见 [venue_adapters.py](venue_adapters.py) 和[六份独立样例](examples/venue_fees/)。

## 核对与追溯

- 独立结单采用 paper.fees.v1。venue、account、month_utc 必须符合指定范围，statement_id 唯一，execution_id 每笔各一条。每条 status 必须为 final，fill_count 声明完整期间成交笔数，与两侧记录数核对。成交文件与结单内容完全相同时拒绝通过。
- 按成交编号匹配，核对 fee_asset 和 total_fee。差额等于导出费用减结单费用。缺证、重复、仅单侧记录或币种不同不计算差额。明确零费用也需要结单佐证。汇总仅覆盖可比较项，整个平台通过还要求无输入问题、差异或缺口。不能用总额相等覆盖逐笔差异。
- 页面点击成交、结单行号可核对原文。JSON 保留双侧文件 SHA256、表头、物理起止行、字段映射、转换后数值、差异和映射规则摘要。带引号的跨行记录按完整 CSV 记录解析。无成交编号的输入错误在对应文件的 issues 中列出，待核编号数不包含无法识别的行。
- 只有股票费用核对通过且满足[原有预检](LOCAL_TRADES.md)的空仓和成交约束时才写 normalized.csv。lineage 关联标准记录号、成交原行及结单行。费用结论与预检结论分开。交易所现货保留在 JSON，不能直接进入美股 FIFO。
- 费用结单与成交导出由不同的模拟 CSV 提供。文件摘要和声明笔数不能证明外部来源独立、资料完整或平台真实。未验证实际平台模板、跨币种费用折算、资金及持仓结单、真实权限和结算。

## 固定场景

| 场景 | 逐笔一致 / 差异 / 待核 | 预期 |
| --- | --- | --- |
| 正常 | 7 / 0 / 0 | North 0.20 USD、Harbor 0.15 USD，Orbit 0.00025 XCO 和 −0.003 USD，含一笔明确零费 |
| 字段缺失 | 3 / 0 / 4 | North 缺总费用列，Harbor 场地费空值，Orbit 缺费用币种 |
| 费用不一致 | 3 / 4 / 0 | North 两笔差额为 +0.01 与 −0.01 USD。Harbor 相差 −0.01 USD，Orbit 相差 +0.00001 XCO |
| 证据不足 | 3 / 0 / 4 | North 未确认，Harbor 缺整份结单，Orbit 缺零费成交对应行 |

四个场景复用独立维护的成交与费用原件，异常只在演练副本注入。原件顺序不同，三个平台故意复用 T1 和 T2。
