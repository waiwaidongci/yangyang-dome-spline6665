from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = ("id, dataset_id, shift, state, tolerance_cd_m2, selected_angles, "
           "dispatched, readings, tolerance_mask, worst_case, created_at, updated_at")


def insert(conn, plan):
    return conn.execute(
        f"""INSERT INTO retest_plans(
            id, dataset_id, created_by, shift, state, tolerance_cd_m2,
            selected_angles, dispatched, readings, tolerance_mask,
            ensemble, worst_case)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        RETURNING {SUMMARY}""",
        (
            uuid4(), plan["dataset_id"], plan["created_by"], plan["shift"],
            plan["state"], plan["tolerance_cd_m2"],
            Jsonb(plan["selected_angles"]), Jsonb(plan["dispatched"]),
            Jsonb(plan["readings"]), plan["tolerance_mask"],
            Jsonb(plan["ensemble"]), Jsonb(plan["worst_case"]),
        ),
    ).fetchone()


def retrieve(conn, plan_id):
    return conn.execute(
        f"SELECT * FROM retest_plans WHERE id=%s", (plan_id,),
    ).fetchone()


def list_for_dataset(conn, dataset_id, limit, offset):
    return conn.execute(
        f"""SELECT {SUMMARY} FROM retest_plans WHERE dataset_id=%s
        ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s""",
        (dataset_id, limit, offset),
    ).fetchall()


def update(conn, plan_id, payload):
    sets = ", ".join(f"{key}=%s" for key in payload)
    values = [
        Jsonb(value) if isinstance(value, (dict, list)) else value
        for value in payload.values()
    ]
    return conn.execute(
        f"""UPDATE retest_plans SET {sets}, updated_at=now()
        WHERE id=%s RETURNING {SUMMARY}""",
        (*values, plan_id),
    ).fetchone()
