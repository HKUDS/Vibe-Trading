# 交易员简报与偏好管理

在仓库根目录用 Python 3.12 标准库生成九份可核对的离线 HTML 与 JSON。使用新目录，打开 `paper-briefs/index.html`。整套演练仅使用固定 demo/core 美元模拟组合、合成成交与虚构偏好。无外部模型、账户、审批或下单调用。

```sh
python3.12 -BS -m maintenance.journal.examples.brief_trial paper-briefs
```

## 与当前组合一起验收

在仓库根目录指定一个新目录，生成后可重复只读核验。

```sh
python3.12 -BS -m maintenance.journal.examples.combined_brief combined
python3.12 -BS -m maintenance.journal.examples.combined_brief combined --verify
```

打开 `combined/index.html`。六个场景直接读取 `simulation/baseline/portfolio/` 的原快照。冲突、更正、清除三页共用正常快照。简报按调整前的持仓核对，选择任一固定检查的「调整前后」可定位[模拟再平衡](PORTFOLIO_REBALANCE.md)的对应行。建议和复核状态沿用原记录。

个人偏好可分别定位到声明编号、版本、时间、固定检查和持仓依据。策略绩效可按时间窗跳转至原行和该版本的分配。以第 6 行卖出为例，分配 #7 对应 Alpha v2，#8 对应 Beta v1，可在成交明细回看该轮归因。简报的五行成交属于 demo/core，和再平衡目录附带的 paper/sample 运行演练分开。

复算会先核对原组合和再平衡，再在临时偏好库重放声明、冲突、更正与清除。九份 JSON 须符合原样例摘要，各页也须与复算一致。成功时输出 60 个固定文件的汇总摘要（原 42 份和九组 HTML、JSON），失败返回 2。偏好库不随简报保存。独立运行演练的可变记录、数据库和模拟角色密钥不计入固定摘要，整个演练目录应留在本机。清除页不含声明，其他演练页保留各自导出时的内容。

## 如何核对

- 沿用[六个固定组合](PORTFOLIO_LIMITS.md)和 paper-v1 的九项确定性检查。个人偏好单独比较，不能改写数字、消除超限或绕过缺证。正常场景的 AAA 占比和现金占比均为 30%，符合固定限额，但偏离演示的 25% 单标的上限和 35% 现金下限。
- 同一 UTC 截止时点，持仓来自快照，已平仓样本来自[统一策略总览](STRATEGY_OVERVIEW.md)的归因计算。成交历史与持仓快照相互独立。假设导入历史期初空仓，仅统计导入文件内可见的成交，不能证明历史完整性或重建当前持仓。CSV 只有成交时间，无法核实取得时间。
- 按策略及版本精确匹配。近 30 日按最终平仓所在自然日计算，包含截止日。赔率为平均盈利除以平均亏损绝对值，缺少任一类样本时单列。归因不足时排除相关整轮并提示。交易次数按成交行计，账户轮次跨策略合并。历史行为只陈述事实。
- 点击证据链接核对持仓、报价、快照时间、规则、策略版本、分配序号、运行、决定、订单、CSV 原行和偏好声明。JSON 中 risk 保留核验结果，history 保留历史口径、行号和分配，profile 为截止时仍可用的声明，personal 为冲突及逐项比较。摘要用于核对输入版本，无法证明真实性。
- 缺价、过期时，依赖净值的偏好比较显示待核。混合场景仍保留 Alpha 超预算 1,500 USD。案例页为独立静态快照，切换场景不会写入记忆。

## 本机管理

下列命令从新建目录开始，使用演示交易员 paper-01 和来源编号。请把记忆库及报告留在本机私有目录。首次修改使用版本 0，以后使用上一次修改返回的整数或 show 显示的 revision。写入时刻采用 UTC 整秒，不能早于上次修改。来源编号对应主动声明，由使用者保管其依据。

```sh
python3.12 -BS -m maintenance.journal.examples.portfolio_trial paper-snapshots
python3.12 -BS -m maintenance.journal.trader_brief init private-memory
python3.12 -BS -m maintenance.journal.trader_brief add private-memory paper-01 single \
  --kind max_symbol_pct --pct 25 --source declaration-1 --revision 0 --at 2026-01-30T14:45:00Z
python3.12 -BS -m maintenance.journal.trader_brief show private-memory paper-01
python3.12 -BS -m maintenance.journal.trader_brief correct private-memory paper-01 single \
  --kind max_symbol_pct --pct 30 --source declaration-2 --revision 1 --at 2026-01-30T14:50:00Z
python3.12 -BS -m maintenance.journal.trader_brief export private-memory paper-01 \
  --snapshot paper-snapshots/index.input.json --fills maintenance/journal/examples/strategy_fills.csv \
  --allocations maintenance/journal/examples/strategy_allocations.json --opening-flat \
  --as-of 2026-01-30T15:00:00Z --output private-report
```

新建条目使用 add，修正同一指标使用 correct。历史版本在清除前可用 `show private-memory paper-01 --as-of 2026-01-30T14:49:00Z` 查询。相同秒的修改取较高版本。并发旧版本写入会被拒绝。输出目录必须是新路径。

| 字段 | 含义 | 固定规则边界 |
| --- | --- | --- |
| max_symbol_pct | 单标的占净值上限 | 最高 35% |
| max_strategy_pct | 单策略占净值上限 | 最高 45% |
| min_cash_pct | 最低现金比例 | 至少 20% |
| min_invested_pct | 最低持仓比例 | 最高 80% |

声明取 0 至 100 的整数百分比。多来源同值合并保留出处，不同值全部暂停。超出固定规则边界、现金下限与持仓下限之和超过 100%、最低持仓超过标的或策略权重容量、净值已知时超出策略资金预算容量，均提示冲突并暂停涉及的声明。冲突检查按比例与金额计算，未验证整股交易可行性。偏好不会修改模拟再平衡方案。

演练的「偏好冲突」页包含三个冲突。「更正后」页清除冲突的第二条单标的声明，调整持仓下限、单策略上限和其余两项偏好，七项比较均符合。「清除后」页只保留独立风控与历史数据。

## 清除范围

在上述演练的版本 2，选择一条命令执行。单项清除会删除指定条目的全部版本。全部清除会删除该交易员的全部声明及历史版本，早期截止日也不能再读取。保留交易员标识、最后操作时间和递增版本以拦截旧写入。

```sh
python3.12 -BS -m maintenance.journal.trader_brief clear private-memory paper-01 single --revision 2 --at 2026-01-30T14:55:00Z
python3.12 -BS -m maintenance.journal.trader_brief clear-all private-memory paper-01 --revision 2 --at 2026-01-30T14:55:00Z
```

清除不会删除原始证据、备份或已导出的静态报告。更正、清除后需重新导出。SQLite 中的交易员标识只隔离数据，未提供多人身份认证或物理介质擦除证明。报告含原始成交与声明来源，不能当作脱敏复核包。
