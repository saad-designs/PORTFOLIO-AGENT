-- One row per trading day, written by the end-of-day job: powers the net-worth chart.
create table if not exists pm.networth_daily (
    session_date date primary key,
    net_worth numeric not null,
    market_value numeric not null,
    cash numeric not null,
    invested numeric not null,
    recorded_at timestamptz not null default now()
);
