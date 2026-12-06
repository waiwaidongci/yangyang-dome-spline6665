CREATE TABLE retest_plans (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    created_by uuid NOT NULL REFERENCES users(id),
    shift text NOT NULL CHECK (char_length(shift) BETWEEN 1 AND 40),
    state text NOT NULL DEFAULT 'planned'
        CHECK (state IN ('planned','observing','reflagged','closed')),
    tolerance_cd_m2 double precision NOT NULL CHECK (tolerance_cd_m2 > 0),
    selected_angles jsonb NOT NULL CHECK (jsonb_typeof(selected_angles) = 'array'),
    dispatched jsonb NOT NULL CHECK (jsonb_typeof(dispatched) = 'array'),
    readings jsonb NOT NULL CHECK (jsonb_typeof(readings) = 'array'),
    tolerance_mask integer NOT NULL DEFAULT 0,
    ensemble jsonb NOT NULL CHECK (jsonb_typeof(ensemble) = 'object'),
    worst_case jsonb NOT NULL CHECK (jsonb_typeof(worst_case) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (jsonb_array_length(selected_angles) <= 2)
);
