create schema if not exists pm;

create table pm.ledger_entries (
    id bigserial primary key,
    entry_type text not null check (entry_type in (
        'OPENING_POSITION', 'BUY', 'SELL', 'DEPOSIT', 'WITHDRAWAL',
        'DIVIDEND', 'FEE', 'BONUS_SHARES', 'ADJUSTMENT')),
    trade_date date not null,
    symbol text,
    quantity numeric,
    price numeric,
    fees numeric not null default 0,
    amount numeric,
    tax_withheld numeric not null default 0,
    note text,
    source text not null default 'manual',
    created_at timestamptz not null default now(),
    voided_at timestamptz,
    void_reason text
);
create index ledger_entries_date_idx on pm.ledger_entries (trade_date, id);

create table pm.quotes_latest (
    symbol text primary key,
    status text not null,
    reason text not null default '',
    price numeric,
    change numeric,
    change_pct numeric,
    ldcp numeric,
    open numeric,
    high numeric,
    low numeric,
    volume bigint,
    circuit_low numeric,
    circuit_high numeric,
    as_of timestamptz,
    source text,
    received_at timestamptz,
    tv jsonb,
    updated_at timestamptz not null default now()
);

create table pm.price_closes (
    symbol text not null,
    session_date date not null,
    close numeric not null,
    primary key (symbol, session_date)
);

create table pm.job_runs (
    id bigserial primary key,
    job text not null,
    trigger text not null,
    status text not null,
    started_at timestamptz not null default now(),
    finished_at timestamptz,
    summary text,
    items int,
    error text,
    log text
);
create index job_runs_job_started_idx on pm.job_runs (job, started_at desc);

create table pm.settings (
    key text primary key,
    value jsonb not null
);

create table pm.chat_messages (
    id bigserial primary key,
    role text not null,
    content text not null,
    model text,
    created_at timestamptz not null default now()
);

create table pm.alert_rules (
    id bigserial primary key,
    symbol text,
    kind text not null,
    threshold numeric,
    active boolean not null default true,
    last_fired_on date
);

create table pm.alerts (
    id bigserial primary key,
    kind text not null,
    severity text not null,
    dedupe_key text not null unique,
    title text not null,
    body text not null,
    channels jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);
create index alerts_created_idx on pm.alerts (created_at desc);

create table pm.push_subscriptions (
    endpoint text primary key,
    keys jsonb not null,
    created_at timestamptz not null default now()
);
