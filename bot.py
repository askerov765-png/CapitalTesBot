import os
import requests


class CapitalRealClient:
    def __init__(self, api_key: str, identifier: str, password: str):
        self.base_url = "https://api-capital.backend-capital.com"
        self.api_key = api_key
        self.identifier = identifier
        self.password = password
        self.cst = None
        self.security_token = None

    def login(self) -> None:
        resp = requests.post(
            f"{self.base_url}/api/v1/session",
            headers={
                "X-CAP-API-KEY": self.api_key,
                "Content-Type": "application/json",
            },
            json={
                "identifier": self.identifier,
                "password": self.password,
            },
            timeout=15,
        )
        resp.raise_for_status()
        self.cst = resp.headers.get("CST")
        self.security_token = resp.headers.get("X-SECURITY-TOKEN")
        if not self.cst or not self.security_token:
            raise RuntimeError("Login uğurlu olmadı: CST və ya X-SECURITY-TOKEN tapılmadı.")

    def _headers(self) -> dict:
        if not self.cst or not self.security_token:
            self.login()
        return {
            "X-CAP-API-KEY": self.api_key,
            "CST": self.cst,
            "X-SECURITY-TOKEN": self.security_token,
            "Content-Type": "application/json",
        }

    def get_positions(self) -> list:
        resp = requests.get(f"{self.base_url}/api/v1/positions", headers=self._headers(), timeout=15)
        if resp.status_code == 401:
            self.login()
            resp = requests.get(f"{self.base_url}/api/v1/positions", headers=self._headers(), timeout=15)
        resp.raise_for_status()
        return resp.json().get("positions", [])

    def close_position(self, deal_id: str, live: bool) -> dict:
        if not live:
            return {"mode": "DRY_RUN", "action": "CLOSE", "dealId": deal_id}
        resp = requests.delete(
            f"{self.base_url}/api/v1/positions/{deal_id}",
            headers=self._headers(),
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()


def run() -> None:
    live = os.getenv("LIVE_TRADING", "false").strip().lower() == "true"
    target_profit = float(os.getenv("TARGET_PROFIT_USD", "2.0"))
    max_open = int(os.getenv("MAX_OPEN_POSITIONS", "1"))

    client = CapitalRealClient(
        api_key=os.environ["CAP_API_KEY"],
        identifier=os.environ["CAP_IDENTIFIER"],
        password=os.environ["CAP_PASSWORD"],
    )
    client.login()

    positions = client.get_positions()
    gold_positions = [
        p for p in positions if p.get("market", {}).get("epic") in ("GOLD", "XAUUSD")
    ]
    print(f"LIVE_TRADING={live} | Açıq Qızıl mövqeləri: {len(gold_positions)}/{max_open}")

    for item in gold_positions:
        pos = item.get("position", {})
        deal_id = pos.get("dealId")
        pnl = pos.get("profit")
        if pnl is None:
            pnl = pos.get("unrealisedPnl", 0.0)
        pnl = float(pnl)
        print(f"Mövqe {deal_id}: cari PnL = {pnl:.2f} USD | Hədəf = {target_profit:.2f} USD")

        if deal_id and pnl >= target_profit:
            res = client.close_position(deal_id=deal_id, live=live)
            print(f"Bağlama nəticəsi ({deal_id}): {res}")


if __name__ == "__main__":
    run()
