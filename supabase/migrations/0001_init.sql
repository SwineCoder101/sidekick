-- Sidekick schema. technical-spec section 7 with the additions in implementation-spec section 5.
-- The backend connects with the database owner role and bypasses row-level security.
-- The dashboard reads with the anon key and sees demo sessions only.

create table profiles (
  id uuid primary key default gen_random_uuid(),
  first_name text not null,
  last_name text not null,
  date_of_birth date not null,
  address text not null,
  postcode text not null,
  phone_e164 text not null unique,
  email text,
  consent_given_at timestamptz,
  created_at timestamptz not null default now()
);

create table trusted_contacts (
  id uuid primary key default gen_random_uuid(),
  profile_id uuid not null references profiles(id) on delete cascade,
  name text not null,
  phone_e164 text,
  email text not null
);

create table call_sessions (
  id uuid primary key default gen_random_uuid(),
  profile_id uuid references profiles(id),
  elevenlabs_conversation_id text,
  direction text not null check (direction in ('inbound', 'outbound')),
  state text not null default 'greeting' check (state in (
    'greeting', 'readback', 'searching', 'presenting', 'callback_pending',
    'confirming', 'booking', 'done', 'cancelled', 'emergency', 'failed'
  )),
  caller_number text,
  problem text,
  preferred_window text,
  visit_type text check (visit_type in ('in_person', 'phone', 'video')),
  max_travel_miles int,
  max_price_gbp int,
  notes_for_doctor text,
  chosen_option_id uuid,
  readback_accepted_at timestamptz,
  callback_requested boolean not null default false,
  confirmed_at timestamptz,
  confirmed_payload jsonb,
  search_generation int not null default 0,
  demo boolean not null default false,
  started_at timestamptz not null default now(),
  ended_at timestamptz
);

create table clinic_options (
  id uuid primary key default gen_random_uuid(),
  session_id uuid not null references call_sessions(id) on delete cascade,
  generation int not null default 0,
  clinic_name text not null,
  address text not null default '',
  phone text not null default '',
  booking_url text not null,
  -- numeric, not int: Availability.price_gbp is a float, so £79.50 survives.
  price_gbp numeric,
  payment text not null default 'unknown' check (payment in ('at_visit', 'prepay', 'unknown')),
  visit_type text not null default 'in_person' check (visit_type in ('in_person', 'phone', 'video')),
  slots jsonb not null default '[]',
  distance_miles numeric,
  notes text not null default '',
  created_at timestamptz not null default now()
);

create table agent_runs (
  id uuid primary key default gen_random_uuid(),
  session_id uuid not null references call_sessions(id) on delete cascade,
  task text not null check (task in ('find_clinics', 'get_availability', 'book_slot')),
  -- Empty until H has created the session.
  h_session_id text not null,
  target_url text,
  status text not null,
  result jsonb,
  agent_view_url text,
  error_code text,
  steps int,
  generation int not null default 0,
  started_at timestamptz not null default now(),
  finished_at timestamptz
);

create table bookings (
  id uuid primary key default gen_random_uuid(),
  session_id uuid not null references call_sessions(id) on delete cascade,
  option_id uuid not null references clinic_options(id),
  slot_start timestamptz not null,
  reference text not null,
  price_gbp numeric,
  confirmed_at timestamptz not null default now()
);

create table events (
  id bigint generated always as identity primary key,
  session_id uuid not null references call_sessions(id) on delete cascade,
  kind text not null,
  payload jsonb not null default '{}',
  created_at timestamptz not null default now()
);

create index call_sessions_profile_id_idx on call_sessions (profile_id);
create index call_sessions_open_idx on call_sessions (started_at desc) where state not in ('done', 'cancelled', 'emergency', 'failed');
create index clinic_options_session_id_idx on clinic_options (session_id);
create index agent_runs_session_id_idx on agent_runs (session_id);
create index bookings_session_id_idx on bookings (session_id);
create index events_session_id_id_idx on events (session_id, id);

-- Row-level security: on for every table. Only anon reads of demo sessions are allowed.
-- No policy on profiles or trusted_contacts, so anon sees nothing there.
alter table profiles enable row level security;
alter table trusted_contacts enable row level security;
alter table call_sessions enable row level security;
alter table clinic_options enable row level security;
alter table agent_runs enable row level security;
alter table bookings enable row level security;
alter table events enable row level security;

create policy anon_read_demo_sessions on call_sessions
  for select to anon using (demo);

create policy anon_read_demo_options on clinic_options
  for select to anon using (
    exists (select 1 from call_sessions s where s.id = clinic_options.session_id and s.demo)
  );

create policy anon_read_demo_runs on agent_runs
  for select to anon using (
    exists (select 1 from call_sessions s where s.id = agent_runs.session_id and s.demo)
  );

create policy anon_read_demo_bookings on bookings
  for select to anon using (
    exists (select 1 from call_sessions s where s.id = bookings.session_id and s.demo)
  );

create policy anon_read_demo_events on events
  for select to anon using (
    exists (select 1 from call_sessions s where s.id = events.session_id and s.demo)
  );

-- Realtime for the dashboard.
alter publication supabase_realtime
  add table call_sessions, clinic_options, agent_runs, events, bookings;
