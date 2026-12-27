"""Project observation names shared by the store and validators."""

EVENT = "event-forecast/v1"
SETTLE = "event-outcome/v1"
MACRO = "macro-vintages/v1"
SECTION = "filing-section/v1"
COMPARE = "disclosure-comparison/v1"
EXTENSIONS = (
    "research-inquiry/v1",
    "call-stream/v1",
    "chart-note/v1",
    "evidence-workflow/v1",
    "panel-trial/v1",
    "panel-rule/v1",
    "panel-part/v1",
    "history-panel/v1",
    "sequence-alert/v1",
    "supply-links/v1",
    "event-reaction/v1",
    "quarter-material/v1",
    "evidence-grid/v1",
    "news-editions/v1",
    "ownership/v1",
    "claim-recall/v1",
    "evidence-impact/v1",
    "target-review/v1",
    "call-guidance/v1",
    "consensus-history/v1",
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
