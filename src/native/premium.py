"""
LINE for Mac: what onLogin's answer handler sends after the getConfigurations(…, 0) reply and
before polling starts (AUDIT_MAC_E2EE §17–§19). All on the /S4 session (same host, headers and
TCompact protocol; only the path differs), every request struct empty:

  PremiumManager::updatePremiumInfo(forceFlags 0) (0x1021d8cec)
    premium switch = configMap "function.premium.common.service" == "Y" (case-insensitive)
    status        switch on and the cache needs it:
                  own Profile.regionCode upper == "JP" → getPremiumStatus     on …/status
                  otherwise                            → getLinePremiumStatus on …/line-premium-status
    dataRetention the cache needs it (switch not checked) → getDataRetention on …/status
    productTiers  switch on and the cache needs it → getProductTiersForClient on …/product-definition
    pargs {1: req {}} = 1C 00 00 (region / no optional field set).
    A cache needs a refresh when it is empty or loadStatus == 2 (last call failed); the status cache
    also when updateRevision < 2. Success stores loadStatus 1 (status: updateRevision 2), failure
    loadStatus 2; no time expiry. The app loads them from SettingService keys premiumStatus /
    premiumDataRetention / premiumProductTiers; here they live in native_local.json "premium".
  then, after every premium reply (failures included) or at once when none was needed:
  ChatService::checkInitServices → ShopService::initialize → ShopService.getSubscriptionStatus on
    /TSHOP4 (service 10000, cmdId 10051), pargs {2: req {}} = 2C 00 00, once per start.

Other triggers (AUDIT_MAC_E2EE §20) use forceFlags: bit 1 status, bit 2 dataRetention, bit 4
productTiers. A forced category is sent whatever its cache says, still only with the switch on for
status / productTiers (JP choice unchanged); the "already in flight → only queue" throttle is for
forceFlags 0 only (one update at a time here, so it never applies).
  7  full sync SyncType 9 PremiumStatusSyncRequest (0x1023b5614); the next step waits for it
  3  PremiumManager::onSessionOperationsReceived (0x1021daf78): an operation type 47
     (NOTIFIED_UPDATE_PURCHASES) whose param1 is "line-premium" (0x1021daf28 getter "param1")

Not sent: getUsersMappedByProfile (only for premium accounts with several profiles).
PremiumCommandHandler::run (0x1021d75c4, §21): the requests of one update go one at a time in the
order status → dataRetention → productTiers; the next is sent only after the previous succeeded,
and the first failure ends the update (the rest is not sent; finish 0x1021d7ac4).
"""

from __future__ import annotations

from . import sync_cache

PREMIUM_BASE = "/EXT/line-premium/common/thrift"
STATUS_PATH = PREMIUM_BASE + "/status"                       # service 130000
LINE_PREMIUM_STATUS_PATH = PREMIUM_BASE + "/line-premium-status"   # service 150000
PRODUCT_DEFINITION_PATH = PREMIUM_BASE + "/product-definition"     # service 160000
SHOP_PATH = "/TSHOP4"                                        # service 10000

SECTION = "premium"
LOADED, FAILED = 1, 2


def _store(client):
    from .local_store import LocalStore, local_file
    return LocalStore(local_file(client.device.tokens_file), client.mid)


def premium_switch(client) -> bool:
    cmap = (sync_cache.load(client.cache_path()).get("configurations") or {}).get("configMap") or {}
    return str(cmap.get("function.premium.common.service", "")).strip().upper() == "Y"


def _needs(rec: dict | None, revision: bool = False) -> bool:
    if not isinstance(rec, dict) or not rec or rec.get("loadStatus") == FAILED:
        return True
    return revision and int(rec.get("updateRevision") or 0) < 2


FORCE_STATUS, FORCE_DATA_RETENTION, FORCE_PRODUCT_TIERS = 1, 2, 4
FORCE_FULL_SYNC = 7
# The app's other trigger (op 47 "line-premium" → forceFlags 3) is not kept: MCP scope only.


def update_premium_info(client, force_flags: int = 0) -> list[str]:
    """updatePremiumInfo(forceFlags): the needed (or forced) premium calls; returns the methods sent."""
    from .fullsync import own_region_code
    store = _store(client)
    cache = store.section(SECTION)
    on = premium_switch(client)
    jobs = []
    if on and (force_flags & FORCE_STATUS or _needs(cache.get("premiumStatus"), revision=True)):
        if own_region_code(client).upper() == "JP":
            jobs.append(("premiumStatus", "getPremiumStatus", STATUS_PATH))
        else:
            jobs.append(("premiumStatus", "getLinePremiumStatus", LINE_PREMIUM_STATUS_PATH))
    if force_flags & FORCE_DATA_RETENTION or _needs(cache.get("premiumDataRetention")):
        jobs.append(("premiumDataRetention", "getDataRetention", STATUS_PATH))
    if on and (force_flags & FORCE_PRODUCT_TIERS or _needs(cache.get("premiumProductTiers"))):
        jobs.append(("premiumProductTiers", "getProductTiersForClient", PRODUCT_DEFINITION_PATH))
    sent = []
    for key, method, path in jobs:
        rec = dict(cache.get(key) or {})
        try:
            res = client.call(method, [[12, 1, []]], path=path)
            rec.update({"loadStatus": LOADED, "data": sync_cache.to_json(res or {})})
            if key == "premiumStatus":
                rec["updateRevision"] = 2
        except Exception:
            rec["loadStatus"] = FAILED
            store.put(SECTION, key, rec)
            sent.append(method)
            break                                     # the handler stops at the first failure
        store.put(SECTION, key, rec)
        sent.append(method)
    return sent


def get_subscription_status(client) -> None:
    """ShopService::initialize: getSubscriptionStatus({}) on /TSHOP4 (answer not used here)."""
    client.call("getSubscriptionStatus", [[12, 2, []]], path=SHOP_PATH)
