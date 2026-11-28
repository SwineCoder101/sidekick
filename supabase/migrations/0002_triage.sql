-- The call decision tree's result on each call (backend/app/triage.py).
-- Safe to run on a database that already has 0001_init.sql.

alter table call_sessions add column if not exists triage_outcome text check (triage_outcome in (
  'emergency_999', 'urgent_same_day', 'pharmacy', 'telephone_appointment', 'face_to_face',
  'urgent_gp_callback'
));
alter table call_sessions add column if not exists triage_rule text;
alter table call_sessions add column if not exists triage_reason text;
alter table call_sessions add column if not exists triaged_at timestamptz;
alter table call_sessions add column if not exists needs_taxi boolean not null default false;
