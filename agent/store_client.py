import time
import httpx


class StoreClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8001", timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def _request_with_retry(self, method: str, path: str, max_retries: int = 4, **kwargs) -> dict:
        delay = 0.5
        for attempt in range(max_retries + 1):
            resp = self.client.request(method, path, **kwargs)
            if resp.status_code == 429 and attempt < max_retries:
                retry_after = resp.headers.get("Retry-After")
                sleep_for = float(retry_after) if retry_after else delay
                time.sleep(sleep_for)
                delay *= 2
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError(f"Exceeded retries for {method} {path}")

    def list_products(self) -> list[dict]:
        data = self._request_with_retry("GET", "/products")
        return data.get("products", data) if isinstance(data, dict) else data

    def get_product(self, product_id: str) -> dict:
        return self._request_with_retry("GET", f"/products/{product_id}")

    def get_metrics(self) -> dict | list:
        return self._request_with_retry("GET", "/metrics")

    def get_change_history(self) -> dict | list:
        return self._request_with_retry("GET", "/change-history")

    def create_restock_order(self, payload: dict) -> dict:
        return self._request_with_retry("POST", "/restock-orders", json=payload)

    def set_price_verified(self, product_id: str, price: float, max_write_retries: int = 2) -> dict:
        last_product: dict = {}
        for _ in range(max_write_retries + 1):
            # Update params/json once you confirm the price route signature above
            self._request_with_retry("POST", f"/products/{product_id}/price", params={"price": price})
            for delay in (0.2, 0.5, 1.0):
                time.sleep(delay)
                last_product = self.get_product(product_id)
                if abs(float(last_product.get("price", -1)) - float(price)) < 1e-6:
                    return {"ok": True, "product": last_product}
        return {
            "ok": False,
            "error": "PRICE_READBACK_MISMATCH",
            "expected_price": price,
            "actual_product": last_product,
        }

    def set_status_verified(self, product_id: str, status: str) -> dict:
        self._request_with_retry("POST", f"/products/{product_id}/status", params={"status": status})
        last_product: dict = {}
        for delay in (0.3, 0.6, 1.2, 2.0):
            time.sleep(delay)
            last_product = self.get_product(product_id)
            if last_product.get("status") == status:
                return {"ok": True, "product": last_product}
        return {
            "ok": False,
            "error": "STATUS_READBACK_MISMATCH",
            "expected_status": status,
            "actual_product": last_product,
        }

    def reset_store(self) -> dict:
        return self._request_with_retry("POST", "/admin/reset")

    def set_faults(self, faults: dict) -> dict:
        return self._request_with_retry("POST", "/admin/faults", json=faults)
