"""Project observation names shared by the store and validators."""

EVENT = "event-forecast/v1"
SETTLE = "event-outcome/v1"
MACRO = "macro-vintages/v1"
SECTION = "filing-section/v1"
COMPARE = "disclosure-comparison/v1"
SCHEMAS = (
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
