export function assertFiniteNumbers(value: unknown, path = "export"): void {
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error(`${path} must contain finite numbers`);
    return;
  }
  if (Array.isArray(value)) {
    value.forEach((item, index) => assertFiniteNumbers(item, `${path}[${index}]`));
    return;
  }
  if (value && typeof value === "object") {
    Object.entries(value).forEach(([key, item]) => assertFiniteNumbers(item, `${path}.${key}`));
  }
}

export function assertFiniteNumber(value: unknown, path: string): asserts value is number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new Error(`${path} must be a finite number`);
  }
}

export function assertFiniteNumberArray(values: unknown, path: string): asserts values is number[] {
  if (!Array.isArray(values)) {
    throw new Error(`${path} must be an array`);
  }
  values.forEach((value, index) => assertFiniteNumber(value, `${path}[${index}]`));
}

export function assertFiniteNumberGrid(
  values: unknown,
  rowCount: number,
  columnCount: number,
  path: string,
): asserts values is number[][] {
  if (!Array.isArray(values) || values.length !== rowCount) {
    throw new Error(`${path} row count differs`);
  }
  values.forEach((row, rowIndex) => {
    if (!Array.isArray(row) || row.length !== columnCount) {
      throw new Error(`${path} column count differs`);
    }
    row.forEach((value, columnIndex) => {
      assertFiniteNumber(value, `${path}[${rowIndex}][${columnIndex}]`);
    });
  });
}

function csvText(value: string): string {
  const safe = /^\s*[=+\-@]/.test(value) ? `'${value}` : value;
  return /[",\r\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
}

export function renderCsvRow<Column extends string>(
  columns: readonly Column[],
  row: Partial<Record<Column, string | number>>,
): string {
  return columns.map((column) => {
    const value = row[column];
    return typeof value === "number" ? String(value) : csvText(value ?? "");
  }).join(",");
}
