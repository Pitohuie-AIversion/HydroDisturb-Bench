"""Short-lived COMSOL license checks. Never load the model or retain a checkout."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Literal

from ..comsol_java.errors import ComsolError
from ..comsol_toolbox.toolbox import execute_java
from .safety import ERR_LICENSE_CHECK_FAILED, ERR_LICENSE_UNAVAILABLE

LicenseMode = Literal["off", "entitlement", "checkout"]


def validate_request(source: Path | None, mode: LicenseMode, products: list[str] | None) -> None:
    if mode not in ("off", "entitlement", "checkout"):
        raise ValueError("license_check must be off, entitlement or checkout")
    if products is not None and (
        not isinstance(products, list)
        or any(
            not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", p)
            for p in products
        )
    ):
        raise ValueError("license_products must contain COMSOL feature names")
    if mode == "off" and products:
        raise ValueError("license_products requires an explicit license_check")
    if mode != "off" and source is None and not products:
        raise ValueError("A license check requires a source MPH or explicit license_products")


def _snippet(source: Path | None, products: list[str], checkout: bool) -> str:
    path = base64.b64encode(str(source.absolute()).encode()).decode() if source else ""
    features = ",".join(json.dumps(p) for p in products)
    # Keep the check in a single process. A successful checkout is released
    # with this JVM, so this is a snapshot, never a reservation.
    code = f"""
    String file = new String(Base64.getDecoder().decode("{path}"), StandardCharsets.UTF_8);
    String[] features = new String[]{{{features}}};
    boolean covered = (file.isEmpty() || ModelUtil.hasProductForFile(file))
        && (features.length == 0 || ModelUtil.hasProduct(features));
    String outcome = covered ? "covered" : "not_covered";
    """
    if checkout:
        code += """
        if (covered) {
            boolean acquired = (file.isEmpty() || ModelUtil.checkoutLicenseForFile(file))
                && (features.length == 0 || ModelUtil.checkoutLicense(features));
            outcome = acquired ? "checked_out" : "checkout_denied";
        }
        """
    return code + 'System.out.println("HYDRO_LICENSE=" + outcome);'


def probe(
    source: Path | None, mode: LicenseMode, products: list[str] | None, *, process_runner=None
) -> dict[str, Any]:
    validate_request(source, mode, products)
    if mode == "off":
        return {"mode": mode, "outcome": "not_checked"}
    features = list(dict.fromkeys(products or []))
    result: dict[str, Any] = {
        "mode": mode,
        "products": features,
        "model_checked": source is not None,
        "reserved": False,
        "outcome": "unknown",
        "checked_at": time.time(),
    }
    try:
        response = execute_java(
            _snippet(source, features, mode == "checkout"),
            standalone=True,
            timeout_sec=90,
            process_runner=process_runner,
        )
    except (ComsolError, OSError, subprocess.SubprocessError) as exc:
        # Do not echo raw FlexNet output, which may disclose license endpoints.
        result["reason"] = getattr(exc, "error_code", type(exc).__name__)
    else:
        matches = re.findall(r"(?m)^HYDRO_LICENSE=([a-z_]+)\r?$", response.get("log", ""))
        valid = (
            {"not_covered", "covered"}
            if mode == "entitlement"
            else {"not_covered", "checked_out", "checkout_denied"}
        )
        if len(matches) == 1 and matches[0] in valid:
            result["outcome"] = matches[0]
        else:
            result["reason"] = "missing_or_invalid_readback"
    if result["outcome"] == "unknown":
        result["error_code"] = ERR_LICENSE_CHECK_FAILED
    elif result["outcome"] in ("not_covered", "checkout_denied"):
        result["error_code"] = ERR_LICENSE_UNAVAILABLE
    return result
