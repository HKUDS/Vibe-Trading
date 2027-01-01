"""On-demand, read-only descriptions of the product's existing input validators."""

from importlib import import_module

# Values are fixed internal references. Never resolve a user-supplied module path.
_MODELS = {
    "thesis-case": "thesis_case.PriceCheck thesis_case.AnnualCase thesis_case.Case",
    "thesis-review": "thesis_case.Review",
    "thesis-strategy": "thesis_strategy.Trial",
    "strategy-feedback": "thesis_strategy.Feedback",
    "research-inquiry": "inquiry.Plan inquiry.Assess inquiry.Scenario",
    "decision-review": "decisions.Decision",
    "call-stream": "outlook.Transcript",
    "chart-note": "chart_notes.Annotation",
    "panel-feed": "panel_feed.Feed",
    "basket-replay": "basket.Request",
    "evidence-workflow": "cadence.Publication",
    "panel-batch": "panel_trial.Batch",
    "panel-trial": "panel_trial.Trial",
    "panel-paper": "panel_trial.Continue",
    "panel-rule": "panel_trial.Rule",
    "panel-part": "panel.Part",
    "history-panel": "panel.Panel",
    "sequence-alert": "cadence.Sequence",
    "rolling-model": "cadence.Rolling",
    "supply-links": "materials.Network",
    "stage-diff": "divergence.Trace",
    "prediction-change": "trained.Explanation",
    "data-coverage": "data_coverage.Request",
    "event-reaction": "reaction.Window",
    "quarter-material": "materials.Quarter",
    "evidence-grid": "materials.Grid",
    "news-editions": "updates.News",
    "ownership": "updates.Indexed updates.Ownership",
    "theme": "updates.Screen",
    "short-cost": "risk_rules.Borrow",
    "cooldown": "risk_rules.Pause",
    "claim-recall": "impact.RecallBasis impact.History",
    "evidence-impact": "impact.Impact",
    "target-review": "impact.Target",
    "call-guidance": "outlook.Guidance",
    "consensus-history": "outlook.Estimates",
    "trained-model": "trained.Model trained.Reload",
    "model-pair": "model_pair.Comparison",
    "factor-search": "factor_search.Search",
    "recover-trial": "recovery.Recovery",
    "operating-sheet": "workbook.Sheet",
    "event-forecast": "observations.Forecast",
    "event-outcome": "observations.Outcome",
}
_HINTS = {
    "macro-vintages": "Input={series,source,license,unit,definition,zone,as_of,rows:[{period,published,"
                       "retrieved,vintage,value}]}. period is an ISO date identifying the observation month; "
                       "as_of,published,retrieved are offset-aware instants, zone e.g. America/New_York. "
                       "source identifies the real releases; license states the allowed use. Keep one metric and "
                       "unit across vintages: a BLS monthly payroll change in thousands is not the PAYEMS level. "
                       "Optional fields maps those five row keys to imported column names. Use the actual "
                       "collection time as retrieved. An official old release fetched today supports historical "
                       "publication reconstruction, not proof it was collected at the old cutoff. A date-only "
                       "publication cannot resolve same-day intraday visibility. Use published=null when no "
                       "release date is known and value=null for a missing observation; preserve the returned gaps.",
    "thesis-review": "Use {case_ref:original thesis revision,observations:[new financial-facts revision],"
                     "as_of:now}. Revalues with the original date and assumptions. "
                     "Check alignment.test separately. A later period does not rewrite opening values.",
    "thesis-case": "For a reverse DCF with a saved thesis send ONLY inverse_of (original thesis revision), "
                   "driver and inverse:{price,low,high,currency,scale,diluted_shares}. Verify valuation.inverse.rows: price and error already reprice each root using the same three statements and DCF (target, mid_year, perpetuity_growth). Do not rebuild them. "
                   "Keeps the original baseline. The root is a constant annual ratio. For constant annual assumptions use AnnualCase (USD millions). Provide supporting and "
                   "opposing metric names, opening_assumptions:{net_working_capital,revolver_balance} only for "
                   "explicit assumptions about working capital and modeled borrowing. No diluted_shares "
                   "input. Scalar drivers: revenue_growth,opex_pct_revenue,capex_pct_revenue,nwc_pct_revenue,tax_rate,"
                   "dividend_payout_ratio,depreciation_amortization,interest_rate,minimum_cash,gross_margin EXCEPT "
                   "the selected driver, given as base and stress. Dcf: risk_free_rate,beta,equity_risk_premium,"
                   "size_premium,country_risk_premium,pretax_cost_of_debt,target_equity_weight,target_debt_weight,"
                   "terminal_growth,exit_multiple,minority_interest,preferred_equity,associate_investments. "
                   "For a saved SEC XBRL fact use evidence_refs=[{revision,locator:source_id,quote:exact "
                   "source_section beginning us-gaap:,side:for}, ...side:against]. Pin the revision under facts. "
                   "For annual valuation use an annual opening, map verified amounts only. State all modeling "
                   "assumptions. No single discount-rate override. Use one driver with scenarios and unit=ratio.",
    "cooldown": "For a saved project basket use only {basket:revision,rule:its exact rule revision,losses,"
                "drawdown,cooldown}. Uses the full ledger. Do not copy days, attach a separate Paper account or resume.",
    "target-review": "Save on the same idea as the supporting revision, day >= creation UTC date. For replacement "
                     "or revocation, replaces is the prior target revision, revision is the supporting source. "
                     "Use the target revision in portfolio_summary review.budget.sleeves[].pin. Revalue after saving.",
    "decision-review": "For a historical basket use {basket:revision,target:0.05,source:hypothetical reason,"
                       "symbol?:AAPL.US,day?:YYYY-MM-DD,through?:basket cutoff}. Omit day for first joint signal. "
                       "The project ledger is separate from ordinary paper accounts. Do not mix review, panel or outcome.",
    "claim-recall": "Save the recall with project_write research on a hypothesis even for zero matches. "
                    "Use only {revision:original guidance, thesis or review revision ID, as_of:'now', query:phrase} "
                    "for exact matching on a saved idea. Otherwise supply instrument,currency,metric,scope,definition, "
                    "as_of='now' for the present and query for ranking. Count distinct cases, not revisions. "
                    "Only historical context; pending is not a failed prediction.",
    "evidence-impact": "project_write research defaults to preview only. as_of='now' for current receipt. "
                       "Use exact evidence revisions, logic=all or any and tests=[{metric,op:gt,value}]. "
                       "Use filing metric names and original stored values/units. Omit snapshot_id for unbound "
                       "holdings. Only on user confirmation resubmit the same config with confirm=true and "
                       "digest=preview.key, outside input. No alert delivery.",
    "research-inquiry": "Plan with either case_ref or baseline. baseline.as_of and window[].due require "
                        "timestamps with offsets. start,end only YYYY-MM-DD. Use decimal fractions for all "
                        "predictions and tolerance (18%=0.18). Use only financial-facts revisions in baseline.facts, "
                        "dependencies and anomaly, copying metric,period_end as period,scope exactly. For explicit historical "
                        "reconstruction use baseline.reconstruction=true. For a US GAAP quarterly filing ratio use "
                        "metric=gross_margin, definition=gross_profit/revenue. Evaluate a case-based plan with "
                        "{action:evaluate,plan:plan_revision,review:thesis_review_revision} only. For a plan "
                        "without case_ref use observations and as_of instead of review. Scenario: assessment is exactly "
                        "the evaluate revision ID, field the metric key or scope, value the new ratio or scope.",
    "quarter-material": "First select/create a project and hypothesis. Save immediately: "
                        "input={instrument,period_end,due,required:[filing,release,call],cik,local:[]}. "
                        "cik fetches the SEC filing automatically. Missing items stay visible. "
                        "Sync again using previous with local excerpts. For date-only sources set published=null, "
                        "published_date=YYYY-MM-DD. Avoid manual filing pagination.",
    "supply-links": "Use the saved quarter-material revision and exact quote. Leave both link.start and link.end "
                    "null when contract dates are unknown. Publication dates do not establish validity.",
    "call-stream": "For read_url set each passage reader_snapshot=source_result.sha256, source=exact URL. "
                   "Use full verbatim quotes. Review reader_check before relying on any statement.",
    "call-guidance": "One object per period, scope and metric: {instrument,metric,period_start,period_end,"
                     "unit,currency,scope,definition,as_of,passages:[{event,occurred,published,retrieved,"
                     "revision,speaker,role,locator,source,excerpt,quote,low,high}]}. Keep quote verbatim. "
                     "For actuals, first save the same-period financial facts. Copy metric, scope, currency and "
                     "definition exactly, set facts to those revisions. Keep literal bounds and unit, e.g. USD billion. "
                     "Use as_of='now' for a current check. Never truncate the receipt timestamp. "
                     "For read_url set each passage reader_snapshot=source_result.sha256, source=exact URL. "
                     "No publication time: published=null, optional published_date. Never use an array as input.",
    "financial-facts": "For SEC USD statements use input={subject:AAPL.US,sec_accession:10-Q/10-K or /A accession,cumulative_income?:bool}. Keep amendments separate. "
                       "It pins XBRL, acceptance and retrieval. cumulative_income=true adds reported revenue_ytd/gross_profit_ytd, never relabelled as quarter values. "
                       "For manual entry put as_of (ISO with timezone) alongside schema and input in config. "
                       "Use schema_version=financial-facts/v1,subject=exact instrument (MSFT.US),sources:[{id,url,method,available_at,retrieved_at,excerpt}],facts. "
                       "For duration use period_start and period_end. For instant use as_of_date. "
                       "A股披露对照：每个公告单独保存。来源只有公开日期时用available_at=null、available_date=YYYY-MM-DD，retrieved_at仍需真实带时区时刻。"
                       "预告与正式数统一metric=parent_profit、scope、definition、期间、CNY，单位按原文万元或千元。"
                       "预告stage=forecast、range=[下限,上限]、value=null、verification_status=partial；修正amendment，快报flash，年报final用verified及原值。"
                       "使用回执revision生成disclosure-comparison/v1。",
    "event-reaction": "Use instrument and benchmark in one complete, same-market 1D result. Replace source and "
                      "bars with market_result=get_market_data _result_file.sha256. Include estimation history.",
    "verify-report": "Verify an existing exported report package with input={summary:the exported summary object,"
                     "sha256:its original digest,expected_sha256:the independently retained original digest}. "
                     "expected_sha256 is optional. Pass the read_run_artifact verification result's json, not its "
                     "envelope or a path. Select an existing project idea for top-level id. This returns valid/scope "
                     "directly, without a new research revision. For the requested tamper test, change one metric "
                     "only in a separate package copy while preserving both digests; never change the original run. "
                     "Verification is report integrity only, not metric recomputation or experiment recovery.",
    "data-coverage": "Use singular symbol, market from the enum, source, start/end ISO dates and observed ISO session dates. "
                     "For the single US holiday use {market:us,symbol:AAPL.US,source:'calendar-only check',"
                     "start:'2025-01-09',end:'2025-01-09',observed:[]}. Read closed, expected, gaps and unknown "
                     "separately: closed is not a source gap. For missing sessions only use exceptions[day]={reason,source} or exceptions=[{day,reason,source}]. A documented halt is a gap, "
                     "it still prevents a complete comparison. Do not send dates/symbols or fetch a new calendar.",
    "theme": "Strictly above means op=gt, at least op=ge. To verify a missing trading date use "
             "data-coverage/v1 for that day with observed=[] before inferring a data gap. "
             "For an existing history-panel use panel=revision, source, tests and cutoffs without rows. "
             "For dated index membership alone use tests=[{metric:member,op:eq,value:1}]. "
             "For a user-defined OHLCV sample replace source and rows with market_result from one raw "
             "daily get_market_data receipt (_result_file.sha256). Use ISO cutoffs at exchange close or later. "
             "Price-only inputs do not establish historical index membership.",
    "research-watch": "Preview idea instruments with {rule:string}. Optional account OR paper revision OR theme.",
    "panel-review": "Use {paper:revision,review:portfolio review object,decision:string,symbol?:basket symbol}.",
    "filing-section": "For a US 10-Q or 10-K use only {subject,sec_accession,item} on a hypothesis. "
                      "For a manual excerpt use subject,section,method,excerpt,url,complete:boolean,available_at,retrieved_at.",
    "disclosure-comparison": "A股预告和年报的scope、definition、metric须逐字相同。公告名称、审计状态、时间和单位写入来源和原单位栏，不能混入口径。"
                             "历史公示视图用reconstruction=true。检查announcements和gaps，无同口径终值不可声称对齐。"
                             "For a peer matrix send only revisions and as_of. Omit claims unless checking specific "
                             "user statements. Preserve scope and definition exactly as stored. Use hypothesis with revisions of two filings, as_of timestamp with offset, "
                             "terms?:English phrases from the text for a focused section diff including unchanged. "
                             "Numeric checks use claims:[{revision,issuer,metric,end,scope,definition,currency,"
                             "op:eq|gt|lt,value:normalized number,quote:exact passage}]. For saved SEC Companyfacts "
                             "XBRL cells add citation:xbrl and quote:'' instead of inventing a quotation. "
                             "Use the same revision for a wrong-issuer check. "
                             "Optional reconstruction:boolean.",
    "evidence-grid": "Use revisions,as_of ISO timestamp with offset,questions:[{question,terms}]. "
                     "Use source-language terms. Add metric only for numeric financial facts.",
    "ownership": "Form 4 or 4/A. For one SEC filing use just instrument and sec_accession. No XML copy needed.",
    "consensus-history": "Hypothesis. Each row: vintage,value,published (null if unknown),retrieved,contributors? "
                         "(licensed only). Check usable and selected before claiming a visible vintage.",
    "operating-sheet": "Use authorized workbook_path instead of workbook for a local xlsx. "
                       "If asked to save mappings, set config.save_preview=true. Only owner confirms. "
                       "For one actual rolling to 4 forecasts prefer the compact input (no other fields): "
                       "{workbook_path,sheet,anchor:{metric,scope,period_end,cell,currency,unit},"
                       "roll:{facts:verified financial-facts revision,cells,growth}}. "
                       "For group sales in USD millions use metric=revenue,scope=consolidated,unit=millions. "
                       "Optional roll.valuation=original valuation revision or roll.consensus=pre-release forecast. "
                       "For an explicitly confirmed remapping, set anchor.scope to the old workbook label, "
                       "roll.scope to the exact reported segment and roll.confirm_scope=true. "
                       "Otherwise use the full sheet schema. "
                       "For rolling updates use one mapping matching the pinned financial fact exactly, "
                       "roll.facts=its revision, cells=next four, growth=four decimal rates. "
                       "Both times require timezone offsets. Do not infer formula results.",
    "trained-model": "Use strategy idea id. With a history-panel replace samples with panel=revision and symbol, label next_close_return. For daily training replace samples,source with symbol,market_result "
                     "(get_market_data 1D max_rows=0 _result_file.sha256). Ordered OHLCV features, "
                     "label next_close_return. ISO instants with zone: last training label through < start < end. "
                     "Add prediction_dates (YYYY-MM-DD array) to use preceding session OHLCV at each open. "
                     "Reload with just {revision,repeat_predictions:true} to replay those inputs.",
    "factor-search": "Use factor or strategy idea id. For an existing history-panel send panel=its revision; "
                     "omit bars,source,membership,theme because the host derives raw bars and dated member evidence. "
                     "For new daily data replace bars,source with market_result "
                     "(get_market_data 1D max_rows=0 _result_file.sha256 string). For Alpha #101 added to "
                     "close ranking use formulas:[{field:close,operator:rank,window:1,scale:1}], "
                     "base:[local:formula0],candidates:[alpha101_101]. Never put formula text into an ID or "
                     "a free-text category into theme (it requires a theme revision). Leave validation sessions "
                     "between train_bars and the reserved holdout, within the requested window.",
    "forward-pair": "For two already bound strategy accounts, link the source reports to this project first. "
                    "Use project_write(action=link,id=each owning strategy idea ID,runs=[{paper_account_id}]) "
                    "separately. A project-wide link does not select the strategy. Read both query=stages. "
                    "project_write(action=research,id=original idea ID,config={schema:forward-pair/v1,input:{"
                    "candidate:other idea ID,original:original binding ID,replacement:candidate binding ID,"
                    "start:future YYYY-MM-DD,end:later YYYY-MM-DD,min_sessions:integer >=2,margin:fraction}}). "
                    "Never substitute account IDs for binding IDs. No performance until shared closes exist.",
    "model-pair": "For an existing local historical comparison pass only {replay:its revision ID}.",
    "rolling-model": "Use input={action:preview,rule:{revision,windows,window_size,drift,cooldown,points}}. "
                     "For a daily OHLCV model add rule.market_result (current get_market_data 1D max_rows=0 JSON SHA256), "
                     "optional rule.symbol; points then take only {at,nav,current}, without values. "
                     "Do not supply samples or data_sources: the host derives next-session close labels and prior-close "
                     "inputs in the original feature order and original label units. Fetch the original source, "
                     "adjustment and units, including the previous known bar at the original training cutoff. "
                     "through is the actual exchange-close label cutoff; finished follows through and start/end bound "
                     "later predictions. Other features/labels retain the explicit sourced-sample path. "
                     "This is a preview; no account or scheduler enable is needed.",
    "panel-rule": "For a monthly membership basket use panel=exact history-panel revision, text=user statement, "
                  "cadence=monthly, tests=[{metric:member,op:eq,value:1}], weight=total fraction e.g. 0.3. "
                  "Apply ranking separately on basket-replay, not on each security in the rule.",
    "basket-replay": "One rule uses share=1 even if it invests only 30% (panel-rule.weight=0.3). "
                     "Use rank_by=close for closing price and volume for trading volume. Continue with previous. "
                     "For a fixed-share exit experiment save an idea note first (basket-exit-plan/v1 JSON: "
                     "panel,rules=[rule revision],symbol,entry_day,quantity,sessions,phase=open,fee_schedule=legacy_v1,source). "
                     "Select its revision as exit_plan for a new single-stock top_n=1 replay. Optional exit_on changes only its exit date.",
    "panel-trial": "One historical backtest. Supply revision of the panel-rule, symbol, cash and optional start/end. "
                   "First five sessions warm up. slippage_bps defaults to 5. Native Paper US per-share fees "
                   "apply separately. No flat notional commission override. Do not substitute fees silently. "
                   "Afterwards the user can select this trial in Projects to start local Paper.",
    "panel-paper": "Owner chooses replay in Projects. Do not substitute a new manual Paper account or a panel-batch.",
    "history-panel": "Read rows:<revision>:<symbol> to verify the actual time series. "
                     "Use parts=[panel-part revision IDs] for daily bars and revisions=[financial-facts "
                     "revision IDs] for verified project filings. Use the exact metric, metrics={other_metric:unit}, "
                     "units={fundamental:USD,estimate:USD,event:flag}. Current membership cannot prove historical coverage. "
                     "For an extension set previous to the prior panel revision, copy its input including source "
                     "verbatim and append to both parts and revisions. Previous alone does not import any rows.",
    "panel-part": "For 1..240 raw US daily bars pass only market_result (JSON SHA256, not CSV). Optional securities "
                  "maps symbol to historical ID, default qualified symbol. Membership needs separate sourced records.",
    "recover-trial": "Export or inspect only. The user can rerun from Projects.",
}


def _compact(node):
    if isinstance(node, list):
        return [_compact(v) for v in node]
    if not isinstance(node, dict):
        return node
    return {k: _compact(v) for k, v in node.items() if k != "title" or isinstance(v, dict)}


def portfolio_fields(section):
    """Report only the requested review field and its referenced subtypes."""
    from src.portfolio.review import Review

    if isinstance(section, list) and len(section) == 1:
        section = section[0]
    if section == "list":
        return dict(fields=list(Review.model_fields),
                    usage='Use funds for ETF comparison (periods=[] on both if no matching returns). '
                          'For account capabilities read accounts returned by review with paper_account + paper_marks '
                          'or a broker snapshot. No separate accounts input. '
                          'Review={"fields":"budget"} for weighted suggestions, tree for hierarchical targets, '
                          'candidates for unheld names, flows for funding. Pass one section without account data.')
    if not isinstance(section, str) or section not in Review.model_fields:
        raise ValueError('Choose one section from review={"fields":"list"}.')
    schema = Review.model_json_schema()
    definitions = {}

    def visit(node):
        if isinstance(node, list):
            for item in node:
                visit(item)
        elif isinstance(node, dict):
            if "$ref" in node:
                key = node["$ref"].split("/")[-1]
                if key not in definitions:
                    definitions[key] = schema["$defs"][key]
                    visit(definitions[key])
            for item in node.values():
                visit(item)

    root = schema["properties"][section]
    visit(root)
    shape = _compact({"properties": {section: root}, "$defs": definitions})
    if section in {"relative", "simulation"}:
        shape = dict(upload="For an uploaded Web simulation or basket-relative review JSON use only "
                     "review={input_file:'uploads/name.json'}. Optional aggregate_detail boolean only for simulation.",
                     **shape)
        # Agent receipts are resolved before Review validates the canonical API payload.
        entry = shape["$defs"][section.title()]
        fields = entry["properties"]
        fields["market_result"] = dict(type="string", pattern="^[a-f0-9]{64}$",
            description="Same-run full daily get_market_data JSON _result_file.sha256. "
                        + ("Replaces benchmark_closes and benchmark_source." if section == "relative"
                           else "Replaces bars and source. Keep the original raw prices."))
        if section == "simulation":
            fields["detail_result"] = dict(type="string", pattern="^[a-f0-9]{64}$",
                description="Same-run 5m JSON receipt SHA256. Use with detail_day instead of detail.")
            fields["detail_day"] = dict(type="string", format="date", description="Exchange session of detail_result.")
            entry["required"] = [k for k in entry["required"] if k not in {"source", "bars"}]
            entry["oneOf"] = [{"required": ["market_result"]}, {"required": ["source", "bars"]}]
    if section in {"execution", "journal"}:
        shape["usage"] = (
            "To read the original local project basket, pass " + section + "={basket:{idea,revision}"
            + (",symbol:'MSFT.US',currency:'USD',source:'project_basket'" if section == "journal" else "")
            + "}. Use the owning strategy and basket-replay/v1 revision, not a broker snapshot. "
            "Omit replacement streams, fills, bars and exit rules. Only external fills have a journal. "
            "For execution add reference={idea,revision} for an independent replay and restart_from={idea,revision} for the same-account prefix. Unknown is not a match."
        )
    if section == "funds":
        shape["usage"] = ("Pass both fund records together, exchange-qualified symbols and decimal fees. "
                          "Use an explicit empty periods list on both sides if matching total returns are unavailable. "
                          "Do not infer NAV, spreads or benchmark returns from the market close.")
    if section == "relative":
        shape["usage"] = ("For relative attribution pass contiguous close-to-close periods with matching "
                          "group keys, weights summing to 1 on each side, and decimal returns. Use explicit "
                          "zeros for absent positions. Without a verified journal or stage reference this is "
                          "local data only. For a saved basket instead use basket={idea,revision}, benchmark=SPY.US, currency=USD, source and market_result (same-run full benchmark daily JSON receipt SHA), or benchmark_source and benchmark_closes=[{day,close}]. Omit periods and other pins. For daily equal-weight peers use dated sector_tags. For retrospective active risk use market_model=true with optional matching spreads. Keep these decompositions separate.")
    if section == "tree":
        shape = dict(usage="For two recommendations with capital shares use fields=budget. Tree is for "
                     "parent/child limits and account constraints.", **shape)
    if section == "budget":
        shape["usage"] = ("Use with plan={turnover_limit,fee_bps} (targets derived from budget). Sleeve symbol=MSFT.US, caps use book IDs such as US:MSFT. "
                          "For research targets use pin={idea,revision,day} referencing target-review, same date on "
                          "all sleeves. Use inactive=cash only if requested. Read budget.expiry_preview, never send future sleeve dates. Omit study and report unless linked to a shared-cash Lab job. Mark the Paper book after recording targets.")
    if section == "plan":
        shape = dict(related_sections="Use review.tree for parent / child and account targets, review.flows for "
                     "dated cash, review.budget for weighted research sleeves. Read fields=tree, flows or budget "
                     "separately. These sections sit beside plan.", **shape)
        shape["market_receipts"] = ("For active_risk replace window with market_result, the JSON _result_file.sha256 "
                                    "of one same-basis daily US result for the full universe. Return data must "
                                    "already be available at valuation. Use sector_weights for dated ETF sectors.")
    if section == "simulation":
        shape["market_receipts"] = (
            "Instead of source/bars/detail use market_result=SHA256 of current get_market_data daily receipt, "
            "If explicitly asked for a same-source coarse bar only, aggregate_detail=true derives that "
            "session from complete 5m bars. A discrepancy with published daily data must still be disclosed. "
            "Optionally detail_result=5m SHA256 and detail_day=YYYY-MM-DD. Use max_rows=0 and matching raw prices. "
            "Keep symbol,currency,cash,quantity,slices,participation,take,stop. No array copying."
        )
    return shape


def research_fields(query):
    """Resolve the selected write shape without reading any project or performing work."""
    from src.projects.cadence import KINDS
    from src.projects.research_schemas import SCHEMAS

    query = query.removeprefix("schema:")
    if query == "stages":
        return dict(query="stages", usage="Read existing backtest, holdout and forward eligibility with "
                    "project(action=research,id=selected strategy idea,query=stages). "
                    "This returns checked records and missing stages. It starts no experiment or account.")
    schemas = sorted(set(SCHEMAS) | {s + "/v1" for s in {*_HINTS, *_MODELS, "financial-facts", "research-watch"}})
    if query in ("", "list"):
        return dict(schemas=schemas, routes={
            "thesis-case/v1": "投资假设及三表与DCF联算，年报可用 annual_revision 和常量假设",
            "thesis-review/v1": "新财报复核原假设和估值",
            "forward-pair/v1": "两版策略分别绑定模拟账户后，事前登记同一未来窗口的比较",
            "claim-recall/v1": "从历史观点和复核召回反证，区分样本与失败数",
            "evidence-impact/v1": "预览新证据触发的待复核观点、策略与持仓",
            "research-inquiry/v1": "竞争解释的检验计划、评估和研究反事实",
            "filing-section/v1": "以 SEC 申报编号和章节保存完整原文",
            "disclosure-comparison/v1": "跨报告章节删改、词句和财务金额核验",
            "evidence-grid/v1": "跨文档问题矩阵",
            "theme/v1": "数值条件筛选，分期选股名单与进出",
            "factor-search/v1": "固定基线的因子增量、历史成员覆盖与训练/验证/留出，已有历史面板可直接复用",
            "research-watch/v1": "已有名单的跟踪预览",
            "sequence-alert/v1": "连续条件与事件提醒",
            "evidence-workflow/v1": "重跑材料、问题和证据依赖",
            "panel-rule/v1": "面板上可编辑的策略条件",
            "panel-trial/v1": "从已保存面板规则做单标的回测",
            "panel-paper/v1": "继续该回测的模拟账户",
            "decision-review/v1": "已有共用资金篮子改一次目标，与不操作和原决定复盘，核对首次分歧",
            "basket-replay/v1": "多规则前 N 名共用资金，按收盘价 close 或成交量 volume 等排名",
        }, usage="project(action=research,query=one schema) for input fields. "
                    "Then project_write(action=research,id=idea ID,config={schema,input}).")
    schema = query if query.endswith("/v1") else query + "/v1"
    if schema not in schemas:
        raise ValueError("Unknown research schema. Use project(action=research,query=list).")
    key = schema[:-3]
    result = dict(schema=schema, usage=_HINTS.get(key, "See research-projects for evidence requirements."))
    if key == "history-panel":
        from src.projects.panel import EDITION_CLOCK

        result["usage"] = EDITION_CLOCK + " " + result["usage"]
    if key == "financial-facts":
        from src.projects.financial_facts import REQUIRED_FACT_FIELDS

        result["required_fact_fields"] = REQUIRED_FACT_FIELDS
    shapes = []
    for ref in _MODELS.get(key, "").split():
        module, name = ref.split(".")
        model = getattr(import_module("src.projects." + module), name)
        shape = _compact(model.model_json_schema())
        # Keep the caller-facing arguments on the first page, before nested types.
        if "$defs" in shape:
            shape["$defs"] = shape.pop("$defs")
        shapes.append(shape)
    if key in {"theme", "trained-model", "factor-search"}:
        omit = {"theme": {"rows"}, "trained-model": {"samples"},
                "factor-search": {"bars", "source", "membership", "theme"}}[key]
        manual = shapes[0]
        fields = {k: v for k, v in manual["properties"].items() if k not in omit}
        fields["panel"] = dict(type="string", description="Saved history-panel revision from this project.")
        required = [k for k in manual["required"] if k in fields] + ["panel"]
        if key == "trained-model":
            fields["symbol"] = dict(type="string")
            fields["label"] = dict(const="next_close_return")
            required.append("symbol")
        shapes.insert(0, dict(manual, properties=fields, required=required))
    if key == "panel-part":
        fields = dict(market_result=dict(type="string", pattern="^[a-f0-9]{64}$"),
                      securities=dict(type="object", additionalProperties=dict(type="string")))
        shapes.insert(0, dict(type="object", properties=fields, additionalProperties=False,
                              required=["market_result"]))
    if key == "event-reaction":
        manual = shapes[0]
        fields = {k: v for k, v in manual["properties"].items() if k not in {"source", "bars"}}
        fields["frequency"] = {"type": "string", "const": "daily", "default": "daily"}
        fields["market_result"] = dict(type="string", pattern="^[a-f0-9]{64}$",
                                       description="JSON _result_file.sha256 from one daily get_market_data "
                                       "result containing both symbols through the study cutoff.")
        required = [k for k in manual["required"] if k in fields]
        shapes.insert(0, dict(type="object", properties=fields, additionalProperties=False,
                              required=[*required, "market_result"]))
    if shapes:
        result["input_alternatives"] = shapes
    if schema in KINDS:
        result["wrapper"] = {"action": "preview", "rule": "put fields of the selected input here"}
    return result


INQUIRY_ROUTE = (
    "To check numeric claims in saved filings, use disclosure-comparison/v1 on a hypothesis in this project. "
    "For SEC Companyfacts XBRL do not fetch prose. Each claims item uses citation=xbrl, quote='', "
    "revision,issuer,metric,end,scope,definition,currency,op (gt/eq/lt),value in normalized units. "
    "For cross-document questions use evidence-grid/v1. Use saved revisions directly. "
    "For competing explanations or a measured anomaly use this hypothesis. "
    "Inspect project(action=research,query=research-inquiry/v1) without id. "
    "To save a requested test use project_write action=research, id=idea_id and schema research-inquiry/v1. "
    "Plan with baseline and the selected facts if there is no valuation. "
    "Record unavailable evidence as deferred. Do not retrieve outcomes before locking predictions."
)


BASKET_REVIEW = (
    "For manual weight, no-action or first divergence: project_write(action=research,id=idea_id,"
    "config={schema:decision-review/v1,input:{basket:this revision,target:fraction,source:user rationale}}). "
    "Omit symbol and day for the first joint selection. No panel reads needed. Audit via project(action=research,"
    "id=idea_id,query='audit:<revision>')."
)


def research_pin(note):
    """Describe a saved input without embedding its price history in the project index."""
    import json

    if not note.schema or note.filed_reference:
        return {}
    pin = dict(schema=note.schema, revision_id=note.revision_id)
    if note.schema == "financial-facts/v1":
        return dict(pin, actions=INQUIRY_ROUTE + " For 证据联动复核 use project_write(action=research, "
                    "id=idea_id, config={schema:evidence-impact/v1,input:{revisions:[revision_id],instrument,"
                    "as_of:'now',logic:all,tests:[{metric,op:gt,value}]}}). This previews without saving "
                    "or notifying. Use the filing's stored units. No export required.")
    if note.schema in {"research-inquiry/v1", "thesis-case/v1"}:
        try:
            case = json.loads(note.content)["input"]
        except (TypeError, KeyError, ValueError):
            return pin
        if not isinstance(case, dict):
            return pin
    if note.schema == "research-inquiry/v1":
        action = case.get("action")
        if action == "evaluate":
            return dict(pin, action=action, actions="研究反事实: project_write(action=research,id=idea_id,"
                        "config={schema:research-inquiry/v1,input:{action:scenario,assessment:revision_id,"
                        "kind:fact|assumption|scope,field,value,rationale}}). One per change, same assessment. "
                        "Do not create new valuations. Fact uses opening scale; assumption uses first year.")
        return dict(pin, action=action)
    if note.schema == "basket-replay/v1":
        return dict(pin, actions=BASKET_REVIEW)
    if note.schema == "thesis-case/v1":
        if not isinstance(case.get("test"), dict) or not all(
            case["test"].get(k) for k in ("metric", "definition", "scope")
        ) or not case.get("currency") or not case.get("instrument"):
            return pin
        recall = {key: case["test"][key] for key in ("metric", "definition", "scope")}
        recall.update(instrument=case["instrument"], currency=case["currency"], as_of="now")
        return dict(pin, actions="Use this revision with thesis-review/v1 as case_ref or thesis-case/v1 "
                    "with input={inverse_of,driver,inverse:{price,low,high,currency,scale,diluted_shares}}. "
                    "历史观点与反证: project_write(action=research,id=idea_id,config={schema:claim-recall/v1,"
                    "input:recall_basis plus query}). It reads matching judgments directly; no exports.",
                    recall_basis=recall)
    if note.schema not in {"panel-part/v1", "panel-rule/v1", "panel-trial/v1", "history-panel/v1", "panel-feed/v1"}:
        return pin
    try:
        doc = json.loads(note.content)
        result = doc["result"]
        for key in ("symbol", "start", "end", "count", "run", "panel", "cursor"):
            if isinstance(result.get(key), (str, int)):
                pin[key] = result[key]
        if note.schema == "panel-part/v1":
            dates = [r["day"] for r in doc["input"]["records"]]
            if dates:
                records = doc["input"]["records"]
                symbols = sorted({r["symbol"] for r in records})
                pin.update(start=min(dates), end=max(dates), symbols=symbols[:8],
                           symbol_count=len(symbols), kinds=sorted({r["kind"] for r in records}))
        if note.schema == "panel-rule/v1":
            pin["actions"] = ("To validate this exact rule use project_write action=research with this idea_id "
                              "and schema panel-trial/v1 input={revision:revision_id,symbol,cash}. "
                              "Then open the saved trial in Projects for owner-only Paper replay. "
                              "Do not regenerate a strategy, issue a generic backtest or substitute panel-batch.")
        if note.schema == "panel-trial/v1":
            pin.update(rule=result.get("rule"), benchmark=result.get("benchmark_name"))
            pin["actions"] = ("For a replay check read this trial revision. Raw bars, not adjusted prices. "
                              "First actual fill in examples, price includes fixed slippage. Only the user can "
                              "confirm Paper in Projects. Do not read the enclosing session directory. "
                              "project_write action=research using this idea_id as id and revision_id as trial. "
                              "recover-trial/v1 input={trial,license,action:export} for a recovery manifest. "
                              "chart-note/v1 for chart annotations. No manual artifact reads needed.")
        if note.schema == "history-panel/v1":
            from src.projects.panel import EDITION_CLOCK

            pin["edition_clock"] = EDITION_CLOCK
            pin["actions"] = (f"To verify actual computed values call project(action=research,id=idea_id,"
                              f"query='rows:{note.revision_id}:<symbol>',limit=5). "
                              "For a saved factor increment with historical members use project_write "
                              "action=research on an active factor/strategy idea in this project, schema "
                              "factor-search/v1 with input.panel=revision_id. Read its input fields using "
                              "project(action=research,query=factor-search/v1). The host retains raw bars, "
                              "member visibility and unknown states; no CSV transcription is needed. "
                              "For editable rules use project(action=research,id=idea_id,query=index) "
                              "for the actual fields and editable_rule. For incremental updates use "
                              "project_write action=research with this idea_id, schema panel-feed/v1, "
                              "input={action:preview,rule:{panel:revision_id,parts:[panel-part revision IDs]}}. "
                              "For a duplicate check preview against the returned result.panel.")
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return pin


def revision_summary(row):
    """Summarize lengthy historical arrays while retaining a precise, authorized read."""
    import json

    if row.get("schema") not in {
        "quarter-material/v1", "thesis-review/v1", "decision-review/v1", "disclosure-comparison/v1", "filing-section/v1", "model-pair/v1", "stage-diff/v1", "trained-model/v1", "panel-rule/v1",
        "history-panel/v1", "panel-part/v1", "factor-bars/v1", "factor-search/v1", "theme/v1", "basket-replay/v1", "panel-paper/v1", "rolling-model/v1",
    } or len(json.dumps(row, ensure_ascii=False)) < 6800:
        return row
    doc = row["document"]

    def trim(values):
        out = {}
        for k, v in values.items():
            if isinstance(v, list) and len(json.dumps(v, ensure_ascii=False)) > 1200:
                if k == "rows" and row["schema"] == "model-pair/v1" and len(v) == 2:
                    out[k] = [trim(arm) for arm in v]
                else:
                    out[k + "_count"] = len(v)
                    if v:
                        out[k + "_first"] = v[0]
                        if len(v) > 1 and isinstance(v[-1], dict):
                            out[k + "_last_date"] = v[-1].get("day", v[-1].get("at"))
            else:
                out[k] = v
        return out

    pin = row["revision"]
    result = dict(row, document={k: trim(v) if isinstance(v, dict) else v for k, v in doc.items()},
                  summary_only=True, full_read=dict(action="research", id=row.get("idea_id"), query="full:" + pin))
    if row["schema"] == "quarter-material/v1":
        # The same filing can appear in both inputs and retained versions. Keep the write receipt
        # and per-kind state on the first page without duplicating quoted text.
        summary = doc["result"]
        result["document"] = {
            "input": {k: v for k, v in doc["input"].items() if k in ("instrument", "period_end", "due", "required", "previous")},
            "result": {
                "status": summary["status"], "version_count": len(summary["materials"]),
                "rows": [{k: v for k, v in entry.items() if k in (
                    "kind", "version", "status", "published", "published_date", "received",
                    "late", "partial", "time_issue", "versions",
                )} for entry in summary["rows"]],
            },
        }
        return result
    if row["schema"] == "theme/v1":
        screen = doc["result"]
        missing = screen.get("missing_by_day")
        if missing is None and len(screen["rows"]) == screen.get("count", len(screen["rows"])):
            missing = {}
            for record in screen["rows"]:
                if record["missing"]:
                    missing.setdefault(record["as_of"][:10], []).append(record["symbol"])
        changes, prior = [], set()
        for version in screen["history"]:
            day, current = version["day"], set(version["members"])
            absent = None if missing is None else missing.get(day, [])
            changes.append(dict(day=day, count=len(current), added=sorted(current - prior),
                                removed=sorted(prior - current), missing=absent))
            prior = current
        result["document"]["result"] = dict(version=screen["version"], members=sorted(prior),
                                             periods=len(changes), changes=changes)
        if len(json.dumps(changes)) > 4000:
            result["document"]["result"] = dict(version=screen["version"], periods=len(changes),
                                                 last=changes[-1], changes_truncated=True)
    if row["schema"] == "thesis-review/v1":
        alignment = doc["alignment"]
        changes = [dict(kind=item["kind"], metric=item["new"]["metric"], issue=item["issue"],
                        end=item["new"].get("period_end") or item["new"].get("as_of_date"), delta=item["delta"])
                   for item in alignment["changes"]]
        value = doc["valuation"]
        result["document"] = dict(input=doc["input"],
                                  alignment=dict(test=alignment["test"], gaps=alignment["gaps"],
                                                 changes=changes[:30], changes_count=len(changes)),
                                  valuation={k: value[k] for k in ("gaps", "version", "impact") if k in value})
        result["document"]["valuation"]["scenarios"] = [
            {k: v[k] for k in ("id", "per_share", "delta", "explicit", "terminal", "equity") if k in v}
            for v in value["scenarios"]]
        result["interpretation"] = "Scenario delta is versus the current base. For a filing impact use valuation.impact."
    if row["schema"] == "decision-review/v1" and doc.get("result", {}).get("basket"):
        decision = doc["result"]
        paths = [dict(plan=p["plan"], account=p["account"], count=p["count"],
                      shown_days=len(p["rows"]),
                      first_after_decision=next((r for r in p["rows"] if r["day"] > decision["day"]), None),
                      last=p["rows"][-1] if p["rows"] else None)
                 for p in decision["paths"]]
        result["document"]["result"] = dict(decision, paths=paths)
    if row["schema"] == "disclosure-comparison/v1" and not doc["comparison"]["sections"]:
        comparison = doc["comparison"]
        matrix = [dict(identity=line["identity"], ranking=line["ranking"],
                       cells={symbol: ({k: cell.get(k) for k in ("normalized", "issue", "revision")} if cell else None)
                              for symbol, cell in line["cells"].items()}) for line in comparison["matrix"]]
        checks = [dict(status=c["status"], gap=c.get("gap")) for c in comparison["checks"]]
        result["document"]["comparison"] = dict(matrix=matrix[:24], matrix_count=len(matrix), checks=checks,
            gaps=comparison["gaps"], sections_count=len(comparison["sections"]),
            announcements_count=len(comparison["announcements"]))
        histories = [dict(identity=line["identity"], history=[
            {k: f[k] for k in ("revision", "stage", "unit", "normalized", "normalized_range",
                              "precision", "visible_from", "comparison_range", "range_issue") if k in f}
            for f in line["history"][-8:]]) for line in comparison["announcements"]
                     if any("normalized_range" in f for f in line["history"])]
        if histories:
            result["document"]["comparison"]["range_checks"] = histories[:4]
    if row["schema"] == "filing-section/v1":
        body = result["document"]["input"].pop("excerpt")
        result["characters"] = len(body)
        result["next_step"] = ("Use the revision ID in evidence-grid/v1 or disclosure-comparison/v1 directly. "
                               "They read the entire saved text. Do not copy the whole filing into the prompt.")
        return result
    if row["schema"] == "model-pair/v1":
        from src.projects.trained import digest

        shared = doc["input"].get("days", [])
        if shared:
            result["saved_common_input"] = dict(
                sha256=digest({k: doc["input"].get(k) for k in ("days", "features", "source")}),
                basis="saved common series and ordered features; not an execution attestation",
                days=len(shared), start=shared[0].get("day"), end=shared[-1].get("day"),
                features=doc["input"].get("features"),
                separate_execution_terms={k: doc["input"][k] for k in
                                          ("cash", "fee_per_unit", "lot", "max_weight", "budget")
                                          if k in doc["input"]},
            )
        arms = doc["result"].get("rows", [])
        if len(arms) == 2 and all(isinstance(arm.get("rows"), list) for arm in arms):
            columns = ["day", "score", "target", "quantity", "shares", "price", "fee", "cash", "nav", "state"]
            action_fields = ("target", "quantity", "shares", "state")
            other = {r.get("day"): r for r in arms[1]["rows"]}
            difference = next((
                dict(day=r["day"], fields=[k for k in action_fields
                     if k in r and k in other[r["day"]] and r[k] != other[r["day"]][k]])
                for r in arms[0]["rows"] if r.get("day") in other
                and any(k in r and k in other[r["day"]] and r[k] != other[r["day"]][k] for k in action_fields)
            ), None)
            compact = []
            for index, arm in enumerate(arms):
                rows = arm["rows"]
                summary = trim(arm)
                for key in ("rows", "rows_first"):
                    summary.pop(key, None)
                reasons = {}
                choices = [
                    (0 if rows else None, "first_decision"),
                    (next((i for i, r in enumerate(rows) if type(r.get("quantity")) in (int, float)
                           and r["quantity"] != 0), None), "first_fill"),
                    (next((i for i, r in enumerate(rows) if difference and r.get("day") == difference["day"]), None),
                     "first_action_difference"),
                    (next((i for i, r in enumerate(rows) if r.get("state") not in (None, "decision")), None),
                     "first_exception"),
                    (len(rows) - 1 if rows else None, "latest_decision"),
                ]
                for position, reason in choices:
                    if position is not None:
                        reasons.setdefault(position, []).append(reason)
                summary.update(
                    arm_index=index, rows_count=len(rows), decision_days=[r.get("day") for r in rows],
                    anchors=[dict(index=i, reasons=reasons[i], values=[rows[i].get(k) for k in columns])
                             for i in sorted(reasons)],
                )
                compact.append(summary)
            result["document"]["result"].update(rows=compact, decision_columns=columns,
                                                first_action_difference=difference)
            result["decision_read"] = (
                "Anchors are saved decisions, not new measurements. For any other day use full_read once, "
                "then read_file(path=returned _result_file.path,pointer="
                "/documents/0/document/result/rows/{arm_index}/rows/{index}). "
                "Find the zero-based index in decision_days; append /explanation for the original feature contributions. "
                "Do not read or repeat every file fragment."
            )
    if row["schema"] == "rolling-model/v1":
        rule = dict(doc["input"].get("rule") or doc["result"].get("rule") or {})
        for key in ("samples", "points"):
            values = rule.pop(key, [])
            rule[key + "_count"] = len(values)
            if values:
                rule[key + "_first"] = values[0]
                rule[key + "_last"] = values[-1]
        result["document"]["input"] = dict(doc["input"], rule=rule)
        target = result["document"]["result"]
        target["rule"] = rule
        target["runs"] = [{k: r[k] for k in ("through", "start", "end", "finished", "status", "reason", "version", "completed")
                           if k in r} for r in doc["result"].get("runs", [])]
        target.pop("runs_first", None)
        target["runs_count"] = len(target["runs"])
        decisions = doc["result"].get("rows", [])
        if "rows_count" in target:
            indices = {0, len(decisions)-1}
            for test in (lambda r: r.get("drift"), lambda r: r.get("status") in {"failed", "expired"}):
                index = next((i for i, r in enumerate(decisions) if test(r)), None)
                if index is not None:
                    indices.add(index)
            keys = ("day", "at", "status", "version", "allowed", "target", "current", "nav", "backfill",
                    "drift", "shift", "reasons", "rechecked", "error")
            target["rows"] = [dict(index=i, **{k: decisions[i][k] for k in keys if k in decisions[i]})
                              for i in sorted(indices) if 0 <= i < len(decisions)]
            target.pop("rows_first", None)
            target["decision_times"] = [r.get("at") for r in decisions]
        result["rolling_read"] = ("This is a saved preview, not a new measurement. Source receipts and sample "
                                  "timestamps remain in the original document. Use full_read once then read_file "
                                  "with pointer /documents/0/document/input/rule/samples for exact labels.")
    if row["schema"] == "factor-search/v1":
        from src.projects.trained import digest
        from src.projects.factor_search import measurement_scope

        target = result["document"]["result"]
        target["measurement"] = doc["result"].get("measurement") or measurement_scope(doc["input"].get("base", []))
        attempts = doc["result"].get("attempts", [])
        keys = ("round", "spec", "status", "reason", "parent", "score", "delta", "similar",
                "expression", "formula", "reused", "paper", "coverage_refs", "biased")
        target["attempts"] = [{k: a[k] for k in keys if k in a} for a in attempts]
        catalog = doc["result"].get("coverage_catalog", {})
        target.pop("coverage_catalog", None)
        for original, saved in zip(attempts, target["attempts"], strict=True):
            if original.get("params") is not None:
                saved["params_sha256"] = digest(original["params"])
            coverage = original.get("coverage")
            if coverage is None:
                coverage = [catalog[key] for key in original.get("coverage_refs", []) if key in catalog]
            if coverage:
                saved["coverage"] = coverage[:3]
                saved["coverage_count"] = len(coverage)
                saved["coverage_omitted"] = len(coverage) > 3
        for key in ("attempts_first", "attempts_last_date"):
            target.pop(key, None)
        target["attempts_count"] = len(attempts)
        bars = doc["input"].get("bars", [])
        if bars:
            result["input_window"] = dict(
                start=min(r["day"] for r in bars), end=max(r["day"] for r in bars), rows=len(bars),
                symbols=sorted({r["symbol"] for r in bars}),
            )
            days = sorted({r["day"] for r in bars})
            train, reserve = doc["input"].get("train_bars"), doc["input"].get("holdout_bars")
            if "evaluation" not in target and type(train) is int and type(reserve) is int and 0 < train < len(days)-reserve:
                target["evaluation"] = dict(basis="saved_input_split; not a new measurement",
                    attempt_scores="development_validation", training_through=days[train-1],
                    validation_start=days[train], validation_end=days[-reserve-1],
                    holdout_start=days[-reserve], holdout_end=days[-1])
        result["score_read"] = ("Attempt score/delta belong to development validation after train_bars, "
                                "not training performance or final holdout. The separate result.holdout is absent "
                                "until explicit finalization; a negative development score is not a measured holdout result. "
                                "score is added-minus-baseline delta.total_return, not the candidate's standalone return. "
                                "independent describes inherited holdout overlap; parent describes feedback. Neither "
                                "changes this increment into a standalone or long-short performance measurement.")
        paper = result["document"]["input"].get("paper")
        if isinstance(paper, dict) and isinstance(paper.get("pages"), dict):
            result["document"]["input"]["paper"] = {
                **{k: v for k, v in paper.items() if k != "pages"}, "page_ids": list(paper["pages"]),
            }
        result["attempt_read"] = (
            "Inspect this saved attempt trail before choosing an ancestor. Use full_read once, then "
            "read_file(path=returned _result_file.path,pointer="
            "/documents/0/document/result/attempts/{round-1}) for the exact spec, similarity and fitted parameters. "
            "A derived project must use its own independent holdout; an old score is not new validation."
        )
        if len(json.dumps(result, ensure_ascii=False)) > 6800:
            fields = ["round", "status", "candidate", "parent", "score", "reason"]
            target["attempt_columns"] = fields
            target["attempt_index"] = [[a.get(k) if k != "candidate" else a.get("spec", {}).get(k)
                                        for k in fields] for a in attempts]
            target.pop("attempts", None)
            target["attempt_details_omitted"] = True
    if row["schema"] in {"basket-replay/v1", "panel-paper/v1"}:
        rows = doc["result"].get("rows", [])
        if rows:
            result["latest"] = rows[-1]
            result["stored_window"] = {
                "start": rows[0]["day"], "end": rows[-1]["day"], "rows": len(rows),
                "fees": round(sum(r["fee"] for r in rows), 8),
                "fills": sum(len(r["fills"]) for r in rows),
                "scope": "saved rows only, not lifetime totals",
            }
            result["document"]["result"].pop("rows_first", None)
            if row["schema"] == "panel-paper/v1":
                trading = [r for r in rows if r["fills"]]
                if trading:
                    result["stored_window"]["first_fill_day"] = trading[0]
                    result["stored_window"]["last_fill_day"] = trading[-1]
                result["cost_note"] = (
                    "Fee excludes price slippage. Zero commission does not imply zero slippage. "
                    "For measured totals check the associated trial or its execution.jsonl fixed_slippage. "
                    "The final members list reflects remaining positions. Merge overlapping saved rows by day."
                )
        if row["schema"] == "basket-replay/v1":
            result["ledger_check"] = dict(action="research", id=row.get("idea_id"), query="audit:" + pin)
            result["decision_review"] = BASKET_REVIEW
            result["continue_replay"] = "Keep input and set previous to this revision and through to a later session."
    if row["schema"] == "panel-rule/v1":
        result["historical_test"] = dict(schema="panel-trial/v1", input=dict(revision=pin),
                                          add=["symbol", "cash"], optional=["start", "end"])
    if row["schema"] == "model-pair/v1" and "days" in doc["input"]:
        result["repeat"] = dict(schema="model-pair/v1", input=dict(replay=pin))
    if row["schema"] == "trained-model/v1" and doc["input"].get("predict"):
        result["repeat"] = dict(schema="trained-model/v1", input=dict(revision=pin, repeat_predictions=True))
    return result
