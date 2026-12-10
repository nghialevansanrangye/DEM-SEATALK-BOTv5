"""Normalize approved company API payloads into catalog rows without I/O."""


def get_api_rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in ("data", "items", "list", "rows", "results", "records", "content", "products"):
            if k in payload:
                result = get_api_rows(payload[k])
                if isinstance(result, list):
                    return result
    return None


def get_field(item, *names):
    fields = {str(k).lower().replace("_", "").replace(" ", ""): v for k, v in item.items()}
    for key in names:
        value = fields.get(key.lower().replace("_", "").replace(" ", ""))
        if value is not None and value != "":
            return value
    return ""


def normalize_catalog(payload, max_rows=50000):
    records = get_api_rows(payload)
    if records is None or not isinstance(records, list):
        raise ValueError(
            "Định dạng JSON chưa hỗ trợ. Cần ví dụ response đã ẩn dữ liệu nhạy cảm để ánh xạ đúng."
        )
    rows = []
    for item in records[:max_rows]:
        if isinstance(item, list):
            rows.append([str(x if x is not None else "") for x in item])
        elif isinstance(item, dict):
            sku = get_field(item, "sku", "sku_id", "skuCode", "product_sku", "sellerSku")
            name = get_field(item, "name", "product_name", "productName", "skuName")
            qty = get_field(item, "quantity", "qty", "stock", "onhand_qty", "wms_qty")
            loc = get_field(item, "location", "locationCode", "binLocation", "shelf")
            barcodes = get_field(item, "barcodes", "barcode", "upc", "ean", "barcodeList")
            if isinstance(barcodes, list):
                barcodes = ",".join(str(v) for v in barcodes)
            row = [""] * 31
            row[0], row[1], row[5], row[12], row[30] = (
                str(x) for x in (sku, name, qty, loc, barcodes)
            )
            rows.append(row)
    return rows
