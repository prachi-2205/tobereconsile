"""
GST Portal API client.

Authentication flow:
  1. POST /services/api/auth/login  – initiate login (triggers OTP to registered mobile)
  2. POST /services/api/auth/login  – verify OTP  → returns auth token
  3. GET  /services/api/rfd/...     – fetch GSTR-2B JSON with auth token

Session tokens are cached in-memory for their valid duration (typically 6 hours).
OTP must be obtained from the user interactively via the web UI.

NOTE:
  The GST portal does not provide a fully public REST API.
  This client uses the same undocumented endpoints the portal's own
  web interface calls.  Behaviour may change if GSTN updates the portal.
  An OTP is always required per session.
"""

import hashlib
import json
import ssl
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

import requests
import urllib3
from requests.adapters import HTTPAdapter

from src.auth.credential_manager import get_credential_manager
from src.models.database import get_db
from src.utils.logger import get_logger

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = get_logger(__name__)


# ── Constants ─────────────────────────────────────────────────────────────────

BASE_URL      = "https://services.gst.gov.in"
LOGIN_URL     = f"{BASE_URL}/services/api/auth/login"
GSTR2B_URL    = f"{BASE_URL}/services/api/rfd/taxpayerapi/v1.0/returns/gstr2b"


def _hash_password(password: str) -> str:
    return hashlib.md5(password.encode()).hexdigest()


# Full browser-like headers to avoid WAF rejection
COMMON_HEADERS = {
    "Content-Type":             "application/json",
    "Accept":                   "application/json, text/plain, */*",
    "Accept-Language":          "en-IN,en-GB;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding":          "gzip, deflate, br",
    "User-Agent":               (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Origin":                   "https://services.gst.gov.in",
    "Referer":                  "https://services.gst.gov.in/services/login",
    "sec-ch-ua":                '"Chromium";v="124", "Google Chrome";v="124"',
    "sec-ch-ua-mobile":         "?0",
    "sec-ch-ua-platform":       '"Windows"',
    "Sec-Fetch-Dest":           "empty",
    "Sec-Fetch-Mode":           "cors",
    "Sec-Fetch-Site":           "same-origin",
    "Connection":               "keep-alive",
}


class _TLSAdapter(HTTPAdapter):
    """Force TLS 1.2+ with a broader cipher list to match what browsers send."""
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT")
        ctx.check_hostname = False
        ctx.verify_mode    = ssl.CERT_NONE
        kwargs["ssl_context"] = ctx
        super().init_poolmanager(*args, **kwargs)


def _make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(COMMON_HEADERS)
    s.mount("https://", _TLSAdapter())
    s.verify = False
    return s


# In-memory session store: gstin → {token, expires_at}
_sessions: Dict[str, Dict] = {}


# ── Session helpers ───────────────────────────────────────────────────────────

def _store_session(gstin: str, token: str, duration_hours: int = 6):
    _sessions[gstin] = {
        "token":      token,
        "expires_at": datetime.utcnow() + timedelta(hours=duration_hours),
    }
    logger.info("Session stored for GSTIN %s (valid %dh)", gstin, duration_hours)


def _get_valid_session(gstin: str) -> Optional[str]:
    sess = _sessions.get(gstin)
    if sess and datetime.utcnow() < sess["expires_at"]:
        return sess["token"]
    return None


def _clear_session(gstin: str):
    _sessions.pop(gstin, None)


# ── GST Portal Client ─────────────────────────────────────────────────────────

class GSTPortalClient:
    """
    Client for a single GSTIN on the GST portal.

    Usage (two-step)::

        client = GSTPortalClient.from_db("24AAHCD9502C1Z1")

        # Step 1 – initiate login (portal sends OTP to mobile)
        result = client.initiate_login()   # {"otp_sent": True, "message": "..."}

        # Step 2 – verify OTP (once user provides it)
        client.verify_otp("123456")        # stores session token

        # Step 3 – fetch GSTR-2B
        data = client.fetch_gstr2b("022024")
    """

    def __init__(self, gstin: str, username: str, password: str):
        self.gstin    = gstin.upper().strip()
        self.username = username
        self.password = password
        self._session = _make_session()

    @classmethod
    def from_db(cls, gstin: str) -> "GSTPortalClient":
        db  = get_db()
        cm  = get_credential_manager()
        row = db.get_gst_gstin(gstin.upper().strip())
        if not row:
            raise ValueError(f"No GST credentials found for GSTIN {gstin}")
        return cls(
            gstin    = row["gstin"],
            username = cm.decrypt(row["username_enc"]),
            password = cm.decrypt(row["password_enc"]),
        )

    # ── Step 1: Initiate login ────────────────────────────────────────────────

    def initiate_login(self) -> Dict[str, Any]:
        """
        POST login credentials to the portal.
        Tries multiple endpoint + payload combinations to handle portal API changes.
        """
        logger.info("Initiating GST portal login for GSTIN %s (user: %s)", self.gstin, self.username)

        # Candidate payloads (plain password, then MD5 hash)
        payloads = [
            {"action": "LOGIN", "username": self.username, "password": self.password,
             "app": "GST", "logintype": "0"},
            {"action": "LOGIN", "username": self.username, "password": _hash_password(self.password),
             "app": "GST", "logintype": "0"},
            {"userName": self.username, "password": self.password, "logintype": "UN"},
        ]

        # Candidate endpoints
        endpoints = [
            f"{BASE_URL}/services/api/auth/login",
            f"{BASE_URL}/services/auth/api/login",
            f"{BASE_URL}/services/login",
        ]

        last_error = "Unknown error"

        for endpoint in endpoints:
            for payload in payloads:
                for send_as_json in (True, False):   # True=JSON body, False=form-encoded
                    try:
                        if send_as_json:
                            resp = self._session.post(
                                endpoint, json=payload, timeout=30,
                                headers={"Content-Type": "application/json"},
                            )
                        else:
                            resp = self._session.post(
                                endpoint, data=payload, timeout=30,
                                headers={"Content-Type": "application/x-www-form-urlencoded"},
                            )

                        logger.debug("GST login attempt %s json=%s → HTTP %d",
                                     endpoint, send_as_json, resp.status_code)

                        if resp.status_code == 405:
                            last_error = f"HTTP 405 at {endpoint}"
                            continue   # try next combination

                        data        = self._safe_json(resp)
                        status_code = str(data.get("status_cd") or data.get("status") or "")
                        message     = data.get("status_desc") or data.get("message") or str(data)

                        if resp.status_code in (200, 201):
                            if "invalid" in message.lower() or "wrong" in message.lower():
                                return {"success": False, "otp_sent": False,
                                        "message": f"Invalid credentials: {message}"}
                            logger.info("Login initiated for %s via %s", self.gstin, endpoint)
                            return {
                                "success":  True,
                                "otp_sent": True,
                                "message":  message or "OTP sent to registered mobile number.",
                                "raw":      data,
                            }

                        last_error = f"HTTP {resp.status_code}: {message}"

                    except requests.exceptions.SSLError:
                        last_error = "SSL error"
                        continue
                    except requests.exceptions.ConnectionError as exc:
                        msg = str(exc)
                        if "10054" in msg or "forcibly closed" in msg.lower():
                            last_error = (
                                "GST portal is blocking the connection. "
                                "Try on a different network or mobile hotspot."
                            )
                        else:
                            last_error = f"Connection error: {exc}"
                        continue
                    except Exception as exc:
                        last_error = str(exc)
                        continue

        return {"success": False, "otp_sent": False,
                "message": f"All login attempts failed. Last error: {last_error}"}

    # ── Step 2: Verify OTP ────────────────────────────────────────────────────

    def verify_otp(self, otp: str) -> Dict[str, Any]:
        """
        Submit OTP and get an auth token.
        On success, the token is cached in _sessions.
        """
        payload = {
            "action":    "EFILING_DASHBOARD",
            "username":  self.username,
            "otp":       otp.strip(),
            "app":       "GST",
            "logintype": "2",
        }
        logger.info("Verifying OTP for GSTIN %s", self.gstin)

        try:
            resp = self._session.post(LOGIN_URL, json=payload, timeout=30)
            data = self._safe_json(resp)

            token = (
                data.get("auth_token") or
                data.get("authToken") or
                data.get("token") or
                (data.get("data") or {}).get("auth_token") or
                ""
            )

            if token:
                _store_session(self.gstin, token)
                logger.info("OTP verified for %s – session established", self.gstin)
                return {"success": True, "message": "Login successful.", "token": token}

            message = data.get("status_desc") or data.get("message") or "OTP verification failed."
            logger.warning("OTP verification failed for %s: %s", self.gstin, message)
            return {"success": False, "message": message}

        except Exception as exc:
            logger.exception("OTP verification error for %s", self.gstin)
            return {"success": False, "message": str(exc)}

    # ── Step 3: Fetch GSTR-2B ─────────────────────────────────────────────────

    def fetch_gstr2b(self, ret_period: str, section: str = "ALL") -> Dict[str, Any]:
        """
        Fetch GSTR-2B JSON for the given return period (MMYYYY).

        Args:
            ret_period:  Return period in MMYYYY format e.g. "032024"
            section:     "ALL" for all sections, or specific key like "B2B"

        Returns the full GSTR-2B data dict.
        """
        token = _get_valid_session(self.gstin)
        if not token:
            raise RuntimeError(
                f"No valid session for {self.gstin}. Please login and verify OTP first."
            )

        params = {
            "gstin":      self.gstin,
            "ret_period": ret_period,
            "opr":        section,
        }
        headers = {**COMMON_HEADERS, "auth-token": token}

        logger.info("Fetching GSTR-2B for %s / %s", self.gstin, ret_period)
        try:
            resp = requests.get(GSTR2B_URL, params=params, headers=headers, timeout=60)
            data = self._safe_json(resp)

            if resp.status_code == 401:
                _clear_session(self.gstin)
                raise RuntimeError("Session expired. Please login again.")

            if resp.status_code != 200:
                raise RuntimeError(
                    f"GSTR-2B fetch failed (HTTP {resp.status_code}): "
                    f"{data.get('message') or resp.text[:200]}"
                )

            # Normalise: some responses wrap in {"data": {...}}
            payload = data.get("data") or data
            if "gstin" not in payload and "docdata" not in payload:
                # Try to unwrap one more level
                for key in data:
                    if isinstance(data[key], dict) and "docdata" in data[key]:
                        payload = data[key]
                        break

            logger.info("GSTR-2B fetched for %s / %s", self.gstin, ret_period)
            return {"success": True, "data": payload, "raw": data}

        except RuntimeError:
            raise
        except Exception as exc:
            logger.exception("GSTR-2B fetch error for %s", self.gstin)
            raise RuntimeError(str(exc)) from exc

    def has_valid_session(self) -> bool:
        return _get_valid_session(self.gstin) is not None

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _safe_json(resp: requests.Response) -> Dict:
        try:
            return resp.json()
        except Exception:
            return {"message": resp.text[:500]}


# ── Convenience wrapper used by Flask routes ──────────────────────────────────

def initiate_gst_login(gstin: str) -> Dict[str, Any]:
    """Called from the web route to start login for a GSTIN."""
    try:
        client = GSTPortalClient.from_db(gstin)
        return client.initiate_login()
    except ValueError as exc:
        return {"success": False, "message": str(exc)}
    except Exception as exc:
        logger.exception("initiate_gst_login error for %s", gstin)
        return {"success": False, "message": f"Unexpected error: {exc}"}


def verify_gst_otp(gstin: str, otp: str) -> Dict[str, Any]:
    """Called from the web route to verify OTP for a GSTIN."""
    try:
        client = GSTPortalClient.from_db(gstin)
        return client.verify_otp(otp)
    except ValueError as exc:
        return {"success": False, "message": str(exc)}
    except Exception as exc:
        logger.exception("verify_gst_otp error for %s", gstin)
        return {"success": False, "message": f"Unexpected error: {exc}"}


def fetch_and_store_gstr2b(gstin: str, ret_period: str) -> Tuple[int, int]:
    """
    Fetch GSTR-2B from portal and store in DB.
    Returns (b2b_count, cdnr_count).
    Raises RuntimeError if session is not valid.
    """
    from src.integrations.gstr2b_processor import GSTR2BProcessor

    client = GSTPortalClient.from_db(gstin)
    result = client.fetch_gstr2b(ret_period)

    if not result.get("success"):
        raise RuntimeError(result.get("message", "GSTR-2B fetch failed"))

    # Wrap in the standard payload format the processor expects
    payload = {"data": result["data"]}
    raw_bytes = json.dumps(payload).encode("utf-8")

    proc = GSTR2BProcessor()
    return proc.process_json_bytes(raw_bytes, gstin, overwrite=True)
