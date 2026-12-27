# Rix Journal Lab · 实验维护线

本分支基于HKUDS/Vibe-Trading维护只读、离线交易复盘。当前定位是可重复验收的研究版本；支持范围由下表和[来源合同](CONTRACT.md)限定。根LICENSE、NOTICE及上游出处保留。

行情CSV与交易CSV分别定义；已有date,ticker,close格式属于[行情子合同](MARKET_DATA.md)，不能据此完成账户成本验收。

本地 Sharadar stocks/SEP 价格快照现有独立的 [只读适配入口](MARKET_DATA.md#本地-sharadar-价格只读适配)：显式选择原始价格字段并核对 SHA256，输出价格与来源口径。它是本地研究工具，不自动接入账户 journal。无需新增依赖或下载订阅数据。

[可复现研究输入包](RESEARCH_BUNDLE.md)在此基础上增加严格JSON任务配置、确定性ZIP和独立离线校验。包保留价格、来源/复权、观测覆盖、规范化请求和文件校验清单；可从公开合成示例开始运行。

[研究包证券身份复核](RESEARCH_SECURITY_IDENTITY.md)用已绑定的采集清单和 TICKERS 原件核对供应商永久标识，保留代码复用、覆盖不足和未知时区的状态。

[SEC Form 4 披露时间收据](SEC_FORM4_EVIDENCE.md)从保存的申报索引复核申报期、受理时间和本机取得时间。

[研究包只读查看器](RESEARCH_VIEWER.md)可将已验证 ZIP 生成为单个离线 HTML，选择代码查看价格图、分页原始价格、显式复权口径和观测覆盖；不需要原始 CSV，也不读取账户或策略。

[离线研究与复盘样例](SYNTHETIC_REPLAY.md)用同一组合成行情和成交，从原始价格生成研究证据和交易报告，并在复制到新目录后独立复算净盈亏。

[本地成交 CSV 复盘](LOCAL_TRADES.md)保留输入 SHA256，并并列展示独立成交现金和 FIFO 盈亏供核对。

[本机 A2A 只读核验演练](A2A_FIFO.md)用独立客户端发现服务、补件并取回合成 FIFO 回执。

在 Web 研究助手中，紧邻轮次可发送「复用上一轮 get_market_data 的 AAPL.US 2026-10-22 日线收盘价」。有历史工具调用 ID 时，可在同一会话发送「复用 get_market_data 调用 ID `<原调用 ID>` 的 AAPL.US 2026-10-22 日线收盘价」。即使原答复已移出最近 100 条消息，系统仍会核对保留的原始证据。答复显示日期、收盘价、币种、来源、复权与原调用 ID。缺失、未知或跨会话 ID 会明确提示缺少匹配证据。

## 维护什么

| 层次 | 本分支责任 |
|---|---|
| 直接维护 | 通用CSV输入合同、费用完整性披露、净盈亏/FIFO统计解释、离线验收与示例 |
| 共享维护 | parser、数字转换、FIFO及目标路径回归；通用缺陷验证后，符合上游范围时再抽出独立贡献 |
| 跟踪而不承诺完整支持 | 上游agent/provider、前端、行情源、shadow、其他券商和市场 |
| 首版边界 | 美股现货USD、单账户单期间、只读历史记录、期初期末空仓；真实来源另行核验 |

富途是首个原生适配候选，已有上游parser可复用；当前没有由真实导出确认的完整列合同，不将“存在适配器”解释为“已覆盖全部费用”。通用CSV的amount表示毛成交额，fee表示该行已确认的同币种总费用，不能由金额差额猜测。

## 可重复运行

Python 3.12。在仓库根目录执行：

```sh
python3.12 -m venv .venv-journal
.venv-journal/bin/python -m pip install --require-hashes -r maintenance/journal/requirements.lock
.venv-journal/bin/python -m pytest agent/tests/test*journal*.py agent/tests/test_generic_split_datetime.py --disable-socket -q
.venv-journal/bin/python maintenance/journal/check_ledger.py --output maintenance/journal/artifacts/synthetic
```

Windows使用.venv-journal/Scripts/python.exe。依赖为目标路径的最小集合，不代表完整agent环境。

check_ledger只生成合成数据，不接受个人交易输入。手工指定配对、Decimal现金与费用独立账本核对文件→标准化→FIFO→public JSON；代码指纹和结果写到指定输出目录。执行时禁用网络socket。真实记录须另按[REAL_DATA.md](REAL_DATA.md)验收，不能用合成通过代替。

## 版本、贡献和维护

当前版本见[VERSION](VERSION)，范围与阶段见[ROADMAP.md](ROADMAP.md)，上游基线与本地补丁见[UPSTREAM.json](UPSTREAM.json)。CI只处理仓库内合成数据，禁止上传真实记录、账户文件或其输出。

个人功能在本实验分支推进，不等待上游接受后才交付。无需为了保持频率或数量继续寻找上游选题；已有贡献的具体回归反馈、适合共享的正确性问题和影响目标链路的依赖变化才触发上游工作。

上游已有相关修复时，固定提交、读diff并按需择取验收，不重复开同一修复的PR，也不无差别同步全部main。需要贡献时从即时上游main独立起步。维护时间以个人项目为主，不以贡献数量作为里程碑，也不承担上游所有子系统的独立支持承诺。

[Agent 评估与治理](AGENT_EVALUATION.md)提供可复跑的任务集、本地报告、版本比较及三项只读 A2A 分析。

[统一策略总览](STRATEGY_OVERVIEW.md)并列近 30 日和历史绩效，按版本追溯原始成交与复核，缺少分配时可准备补证清单。可接入多个模拟策略目录，查看每次运行的持仓、最近检查和下一触发条件。用已确认规则核对导入的模拟成交，追溯[执行偏离](STRATEGY_OVERVIEW.md#核对策略执行偏离)及分配复核记录。[脱敏复核包](REDACTED_REVIEW.md)支持独立离线复算，接收方无须原始账户或角色密钥。

[固定模拟组合风控](PORTFOLIO_LIMITS.md)逐条核对策略预算、含现金权重、共同持仓集中度和组合限额。[六场景对照与复算](PORTFOLIO_LIMITS.md#与统一策略总览一起验收)可从 54 个检查项定位各自的计算、规则和原始记录。

[模拟再平衡与风险对照](PORTFOLIO_REBALANCE.md)沿用六份固定快照，对照调整前后九项限额，逐条查看原始与模拟证据。本机协调人提交建议，独立复核人另行批准或驳回。

[交易员简报与偏好管理](TRADER_BRIEF.md)同一时点查看持仓、策略绩效、历史行为和风险偏好，逐条核对来源。声明可更正和清除，冲突项暂停使用，固定风控独立计算。

[跨平台成交映射与独立费用结单](VENUE_FEES.md)用两家模拟券商和一家模拟现货交易所核对成交、费用币种与逐笔差额，支持从结论追到两侧原行。

[模拟平台只读事件核对](VENUE_SCOPE.md)按授权范围和截止时点核对成交、结算与取得凭证。用带生效区间的映射统一资产身份，区分同名资产、交易对和计价币种。[五个场景的组合验收](VENUE_SCOPE.md#组合验收)可由每笔可见成交追溯事件与映射原行，完整场景另可核对费用结单。
