/**
 * Excel-friendly CSV export helper with UTF-8 BOM (Arabic displays cleanly in Excel)
 * and OWASP CSV formula injection neutralization.
 */
function sanitizeCell(value: unknown): string {
  const raw = value === null || value === undefined ? "" : String(value);
  const formulaSafe = /^[=+\-@\t\r]/.test(raw) ? `'${raw}` : raw;
  const escaped = formulaSafe.replace(/"/g, '""');
  return `"${escaped}"`;
}

export function downloadExcelCsv(
  filename: string,
  headers: string[],
  rows: Array<Array<unknown>>,
): void {
  const lines = [
    headers.map(sanitizeCell).join(","),
    ...rows.map((r) => r.map(sanitizeCell).join(",")),
  ];
  const csv = "\uFEFF" + lines.join("\r\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename.endsWith(".csv") ? filename : `${filename}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export function downloadBulkProductTemplate(): void {
  downloadExcelCsv(
    "foodwise-products-template.csv",
    [
      "name_ar",
      "name_en",
      "brand",
      "category",
      "barcode",
      "pack_size_value",
      "pack_size_unit",
      "is_perishable",
      "price_egp",
      "cost_price_egp",
      "markdown_pct",
      "initial_qty",
      "expires_at",
      "image_url",
    ],
    [
      [
        "زبادي يوناني طبيعي",
        "Greek Yogurt Natural",
        "جهينة",
        "ألبان وأجبان",
        "6223000359999",
        "170",
        "g",
        "true",
        "28.00",
        "21.00",
        "0",
        "20",
        "2027-02-15",
        "https://images.unsplash.com/photo-1488477181946-6428a0291777?w=600",
      ],
      [
        "مكرونة بيني 400 جم",
        "Penne Pasta 400g",
        "الملكة",
        "مكرونة وحبوب",
        "6221007099999",
        "400",
        "g",
        "false",
        "22.00",
        "17.00",
        "0",
        "40",
        "2028-06-30",
        "https://images.unsplash.com/photo-1551462147-ff29053bfc14?w=600",
      ],
    ],
  );
}
