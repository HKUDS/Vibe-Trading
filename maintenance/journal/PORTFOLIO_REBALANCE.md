# 模拟再平衡与风险对照

## 与当前组合一起验收

从仓库根目录用 Python 3.12 标准库运行。生成时指定新目录。

```sh
python3.12 -BS -m maintenance.journal.examples.combined_rebalance integrated
python3.12 -BS -m maintenance.journal.examples.combined_rebalance integrated --verify
```

打开 `integrated/index.html`。六个场景直接读取 `baseline/portfolio/` 中的原快照。选择任何检查项，展开「查看证据」查看调整前和模拟后的计算、规则与来源。减仓建议中的超限项可跳回对照行。复核区单独链接模拟决定。三个受阻场景没有模拟后文件。

复算先核对[固定组合](PORTFOLIO_LIMITS.md)，再用临时角色重建建议与决定，核对 25 份原始 JSON 的固定摘要、所有对照页和模拟目录文件清单。成功时输出 42 个固定文件的摘要，核验失败返回 2。另附的 AAA 总览有独立时间线，仅按原组合流程检查总览页与本地摘要的一致性，不计入固定摘要。整个生成目录含本机角色材料，请留在本机。

## 单独演练

```sh
python3.12 -BS -m maintenance.journal.examples.rebalance_trial paper-replay
```

打开 `paper-replay/index.html`，切换六个场景。每页分开显示建议、复核结果、调整前后净值与现金，以及两项预算、两项策略权重、三个标的集中度、持仓总权重和预算总额占比。展开「查看证据」可分别追溯两侧的规则、持仓、分配、报价和现金。移动时复制整个目录。

| 场景 | 模拟调整与风险对照 | 复核状态 |
| --- | --- | --- |
| 正常 | 持仓不变，九项持续通过 | 无需批准 |
| 共同持仓超限 | Alpha v2 减持 5 股 AAA。AAA 占比从 40% 降至 35%，现金从 3,000 升至 3,500 USD | 待独立复核 |
| 多项超限 | Alpha v2 减持 15 股 AAA。预算占用从 6,000 降至 4,500 USD，权重从 60% 降至 45%，AAA 从 50% 降至 35%，持仓从 90% 降至 75% | 单独演示一次模拟批准 |
| 缺少报价 | 缺 CCC 价格，八项待核 | 阻断 |
| 报价过期 | CCC 价格距截止 301 秒，八项待核 | 阻断 |
| 超限且缺证 | 保留 Alpha v2 超预算 1,500 USD，八项待核 | 阻断 |

## 规则与限制

沿用[固定组合的输入合同、时间和限额](PORTFOLIO_LIMITS.md)。比较时点为 2026-01-30 15:00 UTC。方法 `paper-reduce.v1` 只处理固定 `demo/core` 美元多头模拟组合，按快照报价整股减仓，所得转为现金。假设费用和滑点均为零，净值应守恒。没有目标权重优化、买入、实际成交或账户写入。

1. 对原始快照做九项检查。所有调整都依赖完整的同一组合净值和持仓分配。任何待核项均阻断调整，保留已知结论。总预算高于净值时减仓无法修复，须另行核定预算。
2. 选择可同时减少最多超限项的策略持仓，再优先市值较大者。并列时按策略版本标识和标的代码升序选择。共同持仓案例中，两边各有 20 股 AAA，因此选 Alpha。这个顺序仅用于生成可复现的样例。
3. 把相关超限额换算为美分，取其中最大值除以报价，向上取整且不超过该策略持股。逐步更新快照副本的分配、总持仓和现金，每一步用原时间与原规则复算。不刷新报价或证据时间。只有净值守恒且九项全部通过，才能提交模拟建议。不保证交易额或笔数最小。
4. 调整前文件保存在 `before/`。可比较时，`after/` 保存同一时点的假设结果。受阻时不写调整后的快照和批准记录。演练的建议与决定分别位于 `*.proposal.json` 和 `*.decision.json`，建议文件本身不含批准。演练只对多项超限场景单独调用模拟批准，临时角色密钥随演练结束销毁。

## 分开提交与复核

下列命令展示两个本机角色的独立步骤。沿用已有异常复核工作区时略过初始化。角色密钥应分开保管，工作区留在本机，勿提交凭据。

```sh
python3.12 -BS -m maintenance.journal.exception_cases init paper-desk
python3.12 -BS -m maintenance.journal.rebalance_review propose paper-desk \
  paper-replay/before/shared.input.json --key paper-desk/keys/lead.key \
  --at 2026-01-30T15:00:00Z
```

提交输出状态、建议 SHA256 与记录路径。协调人可以提交。复核人核对建议、输入摘要与复算结果后，将下方 SHA256 替换为本次建议的完整摘要。可选择 `approve` 或 `reject`，必须提供理由。

```sh
python3.12 -BS -m maintenance.journal.rebalance_review approve paper-desk \
  paper-replay/before/shared.input.json --key paper-desk/keys/check.key \
  --at 2026-01-30T15:01:00Z --proposal-sha256 SHA256 --note "模拟复核通过"
```

两次时间均为明确提供的 UTC 模拟时间。复核人必须使用 reviewer 角色，且与建议人不同。系统按团队配置摘要、建议摘要定位原件，重建并核对建议。批准时再次按复核时点检查原证据是否仍有效、方案与模拟快照是否一致。过期只能驳回或补证后新提。原建议与决定分别写入同一目录的 proposal.json 和 decision.json，均禁止覆盖。返回码 0 表示操作完成，1 表示记录了阻断，2 表示输入、权限、复算或写入异常。

仅验证受信本机目录下的角色流程。文件摘要不证明人员身份，也不能防止持有本机全部密钥和写权限的人篡改记录。演练中的复核由程序扮演，与真人独立审批分开统计。批准仅针对指定历史模拟，不生成订单或执行许可。
