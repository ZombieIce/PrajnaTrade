"""Read-only pending account daily presentation, not a grant or scheduler."""
def check_pending_forward_day(roots, release_id, candidate_id, *, receipt_id, account_id, data_authorization_id=None):
    """Only a read-only Chinese daily check. No scheduling, economics or state advance."""
    from prajna_core.data.etf_shadow_real_forward import check_pending_real_forward_data

    result = check_pending_real_forward_data(
        roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
        data_authorization_id=data_authorization_id,
    )
    if result.get("actual_forward") is not False or result.get("schedule_enabled") is not False:
        raise ValueError("Pending daily check cannot claim tracking, performance or scheduling")
    return {**result, "account_id": account_id, "sessions": 0, "trades": 0,
            "performance": None, "tracking_enabled": False}
