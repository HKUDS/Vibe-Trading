"""Project observation names shared by the store and validators."""

EVENT = "event-forecast/v1"
SETTLE = "event-outcome/v1"
MACRO = "macro-vintages/v1"
SECTION = "filing-section/v1"
COMPARE = "disclosure-comparison/v1"
EXTENSIONS = (
    "research-inquiry/v1",
    "decision-review/v1",
    "call-stream/v1",
    "chart-note/v1",
    "panel-feed/v1",
    "basket-replay/v1",
    "panel-review/v1",
    "evidence-workflow/v1",
    "panel-batch/v1",
    "panel-trial/v1",
    "panel-paper/v1",
    "panel-rule/v1",
    "panel-part/v1",
    "history-panel/v1",
    "sequence-alert/v1",
    "rolling-model/v1",
    "supply-links/v1",
    "stage-diff/v1",
    "prediction-change/v1",
    "event-reaction/v1",
    "quarter-material/v1",
    "evidence-grid/v1",
    "news-editions/v1",
    "ownership/v1",
    "theme/v1",
    "short-cost/v1",
    "cooldown/v1",
    "claim-recall/v1",
    "evidence-impact/v1",
    "target-review/v1",
    "call-guidance/v1",
    "consensus-history/v1",
    "trained-model/v1",
    "model-pair/v1",
    "factor-search/v1",
)
SCHEMAS = (
    *EXTENSIONS,
    SECTION,
    COMPARE,
    "desk-comparison/v1",
    EVENT,
    SETTLE,
    MACRO,
    "factor-increment/v1",
    "factor-bars/v1",
    "data-coverage/v1",
    "forward-pair/v1",
)
