-- Agency: worker reports, the CEO's knowledge base and briefings; read state for the inbox.
create table if not exists pm.agent_reports (
    id bigserial primary key,
    agent text not null,
    title text not null,
    summary text not null default '',
    url text,
    symbols text[] not null default '{}',
    importance smallint not null default 3 check (importance between 1 and 5),
    published_at timestamptz,
    created_at timestamptz not null default now(),
    dedupe_key text not null unique,
    briefing_id bigint
);
create index if not exists agent_reports_unseen on pm.agent_reports (created_at) where briefing_id is null;
create index if not exists agent_reports_agent on pm.agent_reports (agent, created_at desc);

create table if not exists pm.knowledge (
    id bigserial primary key,
    kind text not null check (kind in ('rule', 'tactic', 'company', 'fact')),
    symbol text,
    title text not null,
    content text not null,
    sources bigint[] not null default '{}',
    active boolean not null default true,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create unique index if not exists knowledge_key on pm.knowledge (kind, coalesce(symbol, ''), lower(title));

create table if not exists pm.briefings (
    id bigserial primary key,
    created_at timestamptz not null default now(),
    trigger text not null default 'scheduled',
    headline text not null,
    summary text not null,
    recommendations jsonb not null default '[]',
    risks jsonb not null default '[]',
    report_ids bigint[] not null default '{}',
    model text
);

alter table pm.alerts add column if not exists read_at timestamptz;
