"""执行测试前自动刷新 Portal IM (UAT) token 池。

复用 scripts/fetch_portal_tokens.py 的登录链路（EC 公钥 → 密码加密 → pre-unifiedV2），
从 CSV 账号文件批量登录拿新 token，校验 JWT exp 后写回数据库与 data/api_config.json。

触发时机：只在实际执行用例前检查（run_batch 入口），不做定时任务。
仅当 UAT token 池中最早过期的 token 剩余有效期低于阈值（默认 6 小时）时才真正重新登录，
避免每次执行都重新登录把正在运行任务的 token 顶掉（Portal 同账号新 token 会踢掉旧 token）。

可通过环境变量调整：
  PORTAL_UAT_TOKEN_REFRESH=0               关闭自动刷新
  PORTAL_UAT_ACCOUNTS_CSV=<path>           账号 CSV（默认 data/uat_accounts.csv，
                                           表头 email,password[,deviceId]）
  PORTAL_UAT_TOKEN_REFRESH_SKEW_SEC=21600  提前刷新的剩余有效期阈值（秒）
  PORTAL_UAT_TOKEN_MAX_ACCOUNTS=3          单次最多登录几个账号组成 token 池
  PORTAL_UAT_VERIFY_CODE=888888            needOtp=true 时的 unifiedV2 校验码
  PORTAL_UAT_APP_ID=JUPITA                 登录 appId
  PORTAL_UAT_DEVICE_ID=<deviceId>          CSV 未提供 deviceId 时的兜底信任设备
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_PORTAL_CONFIG_NAME = "Portal IM (UAT)"

_TOKEN_SPLIT_RE = re.compile(r"[|\n,;]+")
_THREAD_LOCK = threading.Lock()
_FETCH_MODULE = None

DEFAULT_SKEW_SEC = 6 * 3600
DEFAULT_MAX_ACCOUNTS = 3


def _fetch_module():
    """延迟导入 scripts/fetch_portal_tokens.py，避免未安装 cryptography 时影响应用启动。"""
    global _FETCH_MODULE
    if _FETCH_MODULE is None:
        scripts_dir = str(PROJECT_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import fetch_portal_tokens as module  # noqa: WPS433

        _FETCH_MODULE = module
    return _FETCH_MODULE


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _pool_tokens(value: str) -> List[str]:
    return [token.strip() for token in _TOKEN_SPLIT_RE.split(value or "") if token.strip()]


def _is_uat_name(name: str) -> bool:
    return "uat" in (name or "").lower()


def _uses_portal_session(config: dict) -> bool:
    params = config.get("request_params") or {}
    return bool(params.get("use_portal_session"))


def _is_uat_api(configs: Dict[str, dict], api_name: str) -> bool:
    """判断本次执行的接口是否属于 UAT 链路（只有 UAT 才自动刷新）。"""
    config = configs.get(api_name)
    if not config:
        return False
    if _is_uat_name(api_name):
        return True
    if config.get("type") == "portal_im":
        return False
    if _uses_portal_session(config):
        params = config.get("request_params") or {}
        portal_name = params.get("portal_config_name") or DEFAULT_PORTAL_CONFIG_NAME
        return _is_uat_name(str(portal_name))
    return False


def _refresh_targets(configs: Dict[str, dict]) -> List[str]:
    """所有需要同步新 token 的 UAT 配置行。

    当前 8 个 UAT 接口（Portal IM (UAT) + Supervisor/Fitness/Flight/Hotel/Limo/Q&A/
    TripIdea/eSIM）共用同一账号 token，刷新时统一写回，避免各行列 token 不一致。
    """
    return [
        name
        for name, config in configs.items()
        if _is_uat_name(name)
        and (
            config.get("type") == "portal_im"
            or _uses_portal_session(config)
            or bool((config.get("token") or "").strip())
        )
    ]


def _min_expiry(configs: Dict[str, dict], names: List[str]) -> Optional[float]:
    jwt_expiry_ts = _fetch_module().jwt_expiry_ts
    expiries: List[float] = []
    for name in names:
        for token in _pool_tokens((configs.get(name) or {}).get("token") or ""):
            exp = jwt_expiry_ts(token)
            if exp is not None:
                expiries.append(float(exp))
    if not expiries:
        return None
    return min(expiries)


def get_uat_token_status(configs: Optional[Dict[str, dict]] = None) -> dict:
    """返回 UAT token 池状态（供 Settings 页面展示）。"""
    if configs is None:
        from chat_client import load_api_configs

        configs = load_api_configs()
    targets = _refresh_targets(configs)
    tokens: List[str] = []
    for name in targets:
        tokens.extend(_pool_tokens((configs.get(name) or {}).get("token") or ""))
    unique_tokens = list(dict.fromkeys(tokens))
    return {
        "rows": len(targets),
        "token_count": len(unique_tokens),
        "earliest_expiry": _min_expiry(configs, targets),
    }


def _account_csv_path() -> Optional[Path]:
    raw = (os.getenv("PORTAL_UAT_ACCOUNTS_CSV") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path if path.exists() else None
    preferred = DATA_DIR / "uat_accounts.csv"
    return preferred if preferred.exists() else None


def _portal_base_url(configs: Dict[str, dict]) -> str:
    portal_config = configs.get(DEFAULT_PORTAL_CONFIG_NAME) or {}
    if not portal_config:
        for name, config in configs.items():
            if config.get("type") == "portal_im" and _is_uat_name(name):
                portal_config = config
                break
    url = (portal_config.get("url") or "").strip()
    if not url:
        return ""
    url = url.rstrip("/")
    return url if url.endswith("/api") else f"{url}/api"


def _login_tokens(base_url: str, csv_path: Path, max_accounts: int) -> Tuple[List[str], List[str]]:
    """批量登录，返回 (有效 token 列表, 失败说明列表)。"""
    module = _fetch_module()
    rows = module.load_login_accounts(csv_path)[: max(1, max_accounts)]

    client = module.TokenClient(
        base_url=base_url,
        app_id=os.getenv("PORTAL_UAT_APP_ID", "") or module.DEFAULT_APP_ID,
        password=module.DEFAULT_PASSWORD,
        loadtest_token="",
        timeout_sec=_env_float("PORTAL_UAT_TIMEOUT_SEC", 60.0),
        mail_interval=0.0,
    )
    verify_code = os.getenv("PORTAL_UAT_VERIFY_CODE", "") or "888888"
    fallback_device = (os.getenv("PORTAL_UAT_DEVICE_ID", "") or "").strip() or None

    tokens: List[str] = []
    failures: List[str] = []
    now = time.time()
    for row in rows:
        email = row.get("email") or ""
        try:
            token = client.login_one(
                email=email,
                password=row.get("password") or "",
                verify_code=verify_code,
                device_id=row.get("device_id") or fallback_device,
            )
        except Exception as exc:  # 单账号失败不影响其它账号
            failures.append(f"{email}: {exc}")
            continue
        exp = module.jwt_expiry_ts(token)
        if exp is not None and float(exp) < now:
            failures.append(f"{email}: token 已过期 exp={exp}")
            continue
        tokens.append(token)
        if len(tokens) >= max_accounts:
            break
    return tokens, failures


def _persist_tokens(configs: Dict[str, dict], names: List[str], pool: str) -> None:
    """把新 token 池写回数据库（优先）和 data/api_config.json（兜底）。"""
    db_error = None
    try:
        from app.services.api_config_service import ApiConfigService

        service = ApiConfigService()
        try:
            for name in names:
                config = dict(configs.get(name) or {})
                if not config:
                    continue
                config["token"] = pool
                service.upsert(name, config)
        finally:
            service.db.close()
    except Exception as exc:
        db_error = exc

    json_error = None
    try:
        from chat_client import CONFIG_FILE

        config_path = Path(CONFIG_FILE)
        if config_path.exists():
            with config_path.open(encoding="utf-8") as handle:
                json_config = json.load(handle)
            changed = False
            for name in names:
                if name in json_config:
                    json_config[name]["token"] = pool
                    changed = True
            if changed:
                with config_path.open("w", encoding="utf-8") as handle:
                    json.dump(json_config, handle, ensure_ascii=False, indent=4)
                    handle.write("\n")
    except Exception as exc:
        json_error = exc

    if db_error and json_error:
        raise RuntimeError(f"DB 与 JSON 写回均失败: db={db_error}; json={json_error}")
    if db_error:
        print(f"[portal-token] 警告：数据库写回失败（JSON 已更新）: {db_error}", flush=True)


@contextmanager
def _refresh_lock():
    """进程内线程锁 + 跨进程文件锁，避免并发任务同时重新登录互相踢 token。"""
    lock_path = DATA_DIR / ".portal_token_refresh.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _THREAD_LOCK:
        with lock_path.open("w") as handle:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                locked = True
            except ImportError:
                locked = False
            try:
                yield
            finally:
                if locked:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except Exception:
                        pass


def refresh_before_run(api_name: str, force: bool = False) -> dict:
    """在批量执行前按需刷新 UAT token 池。任何异常都只记录，不阻断测试执行。"""
    summary = {"refreshed": False, "reason": ""}
    if not _env_flag("PORTAL_UAT_TOKEN_REFRESH", True):
        summary["reason"] = "disabled"
        return summary
    if not api_name:
        summary["reason"] = "no api_name"
        return summary

    try:
        from chat_client import load_api_configs

        configs = load_api_configs()
        if not _is_uat_api(configs, api_name):
            summary["reason"] = f"{api_name} 非 UAT 接口，跳过"
            return summary

        with _refresh_lock():
            # 拿到锁后重新读取：其它进程可能已经刷新过
            configs = load_api_configs()
            targets = _refresh_targets(configs)
            if not targets:
                summary["reason"] = "没有可刷新的 UAT 配置行"
                return summary

            now = time.time()
            skew = _env_float("PORTAL_UAT_TOKEN_REFRESH_SKEW_SEC", DEFAULT_SKEW_SEC)
            min_exp = _min_expiry(configs, targets)
            if not force and min_exp is not None and min_exp - now > skew:
                expire_at = datetime.fromtimestamp(min_exp).strftime("%Y-%m-%d %H:%M")
                summary["reason"] = f"token 有效期充足（最早到期 {expire_at}）"
                return summary

            csv_path = _account_csv_path()
            if not csv_path:
                summary["reason"] = "未找到 UAT 账号 CSV（data/uat_accounts.csv）"
                print(f"[portal-token] 跳过自动刷新：{summary['reason']}", flush=True)
                return summary

            base_url = _portal_base_url(configs)
            if not base_url:
                summary["reason"] = "Portal IM (UAT) 未配置 url"
                print(f"[portal-token] 跳过自动刷新：{summary['reason']}", flush=True)
                return summary

            max_accounts = max(1, _env_int("PORTAL_UAT_TOKEN_MAX_ACCOUNTS", DEFAULT_MAX_ACCOUNTS))
            print(
                f"[portal-token] token 即将过期，开始自动刷新：{base_url} "
                f"accounts={csv_path.name} max={max_accounts}",
                flush=True,
            )
            tokens, failures = _login_tokens(base_url, csv_path, max_accounts)
            if failures:
                for item in failures:
                    print(f"[portal-token] 登录失败 {item}", flush=True)
            if not tokens:
                summary["reason"] = "登录未获得任何有效 token"
                print(f"[portal-token] 刷新失败：{summary['reason']}", flush=True)
                return summary

            pool = "|".join(tokens)
            _persist_tokens(configs, targets, pool)
            summary.update({"refreshed": True, "reason": f"已刷新 {len(tokens)} 个 token",
                            "targets": targets, "token_count": len(tokens)})
            print(
                f"[portal-token] 刷新完成：{len(tokens)} 个 token → {', '.join(targets)}",
                flush=True,
            )
            return summary
    except Exception as exc:
        summary["reason"] = f"自动刷新异常：{exc}"
        print(f"[portal-token] {summary['reason']}", flush=True)
        return summary
