"""Handoff criterion for 天象厅边缘亮度标定."""


RULE = {"metric": 'holdout_mae_cd_m2', "operator": '<=', "threshold": 4.5,
        "success_action": 'publish_dome_calibration', "fallback_action": 'repeat_dome_edge_scan'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
