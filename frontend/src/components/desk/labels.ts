import type { TFunction } from "i18next";
import type en from "@/i18n/locales/en.json";
import type { DeskDefinition, DeskStepLabel } from "./types";

export function deskDisplayName({ display_name: name }: Pick<DeskDefinition, "display_name">) {
  return typeof name === "string" && name.trim() ? name : undefined;
}

type Role = keyof typeof en.desk.roles;
type Mode = keyof typeof en.desk.modes;

// Run snapshots expose the pinned display names, without a role ID. Match both
// names so older snapshots and custom roles keep their original display text.
const builtinRolesByName = new Map<string, Role>([
  ["Bull–Bear Debate\u001f多空辩论", "bull_bear_debate"],
  ["Business Quality Analyst\u001f企业质量与反演", "business_quality"],
  ["Research Chair\u001f主席裁决", "chair_decision"],
  ["Commodity Analyst\u001f商品供需与周期", "commodity_analysis"],
  ["Financial Statements Analyst\u001f财报与盈利质量", "company_fundamentals"],
  ["Credit and Bond Floor Analyst\u001f信用与债底", "credit_analysis"],
  ["Crypto Derivatives Analyst\u001f加密衍生品与情绪", "crypto_derivatives"],
  ["Crypto On-chain Analyst\u001f链上与加密市场", "crypto_onchain"],
  ["DeFi Protocol Analyst\u001fDeFi 协议", "defi_protocol"],
  ["Earnings Revision Analyst\u001f盈利预期与修正", "earnings_revision"],
  ["Equity Research Analyst\u001f股票筛选与市场研究", "equity_research"],
  ["Event Research Analyst\u001f事件识别与冲击", "event_research"],
  ["Execution and Microstructure Analyst\u001f执行与微观结构", "execution_analysis"],
  ["Factor Researcher\u001f因子研究与组合", "factor_research"],
  ["Fund and ETF Selector\u001f基金与 ETF 筛选", "fund_selection"],
  ["Independent Risk Reviewer\u001f独立风控与复核", "independent_review"],
  ["Macro Analyst\u001f宏观分析", "macro_analysis"],
  ["Options and Volatility Analyst\u001f波动率、期权设计与 Greeks", "options_analysis"],
  ["Performance Attribution Analyst\u001f绩效归因", "performance_attribution"],
  ["Policy and Geopolitical Analyst\u001f政策与地缘", "policy_geopolitics"],
  ["Portfolio Allocator\u001f配置与组合构建", "portfolio_allocation"],
  ["Portfolio Risk Analyst\u001f组合风险测算", "portfolio_risk"],
  ["Rates and FX Analyst\u001f利率与外汇", "rates_fx"],
  ["Sector Analyst\u001f行业与景气", "sector_analysis"],
  ["Sentiment and Flow Analyst\u001f新闻、社群与资金情绪", "sentiment_analysis"],
  ["Statistical Researcher\u001f统计研究与模型设计", "statistical_research"],
  ["Strategy Backtester\u001f策略设计与回测", "strategy_backtest"],
  ["Technical Analyst\u001f技术形态与量价", "technical_analysis"],
  ["Valuation Analyst\u001f估值建模", "valuation"],
]);

export function deskRoleName(names: Pick<DeskStepLabel, "name_en" | "name_zh">, t: TFunction, language: string, roleId?: string) {
  const { name_en, name_zh } = names;
  const role = roleId ?? (name_en && name_zh ? builtinRolesByName.get(`${name_en}\u001f${name_zh}`) : undefined);
  const fallback = language.startsWith("zh") ? name_zh || name_en : name_en || name_zh;
  return role ? t(`desk.roles.${role as Role}`, { defaultValue: fallback ?? role }) : fallback;
}

export function deskModeName(mode: string, t: TFunction) {
  return t(`desk.modes.${mode as Mode}`, { defaultValue: mode });
}
