# ElevenLabs agent setup

This is the prototype's agent configuration, unchanged except for the tool header and URLs, so an
agent already set up from the prototype keeps working. The backend serves these tools on top of
Sidekick's state machine (`backend/app/voice_tools.py`).

If you already have the prototype's agent: put its ID in `ELEVENLABS_AGENT_ID`, change each tool's
URL to `PUBLIC_BASE_URL/tools/...`, and add the `X-Sidekick-Secret` header to every tool. That is
all.

Otherwise create one agent in the ElevenLabs dashboard (Agents → Create agent → Blank) and fill in
the parts below.

## 1. Voice and settings

- **Voice:** a warm, calm British voice. Set the speed slightly slow if the option is there.
- **Language:** English.
- **LLM:** any fast model with good tool calling.
- **Authentication / security:** leave it **off** (public), so the phone page can connect with just the agent ID.
- **Text-only chat:** on the phone page the caller can type as well as speak. Typing with no call open starts a text-only session with the same agent (the SDK sends the `conversation.text_only` override); during a call, typed messages go into the call. In the agent's **Security** tab, under overrides, turn on **Text only**, or typing without a call will fail to connect. Typed turns use the same tools and backend guards as a call.
- **Dynamic variables:** the phone page sends `caller_name` (= "Margaret") and `channel` (`call` or `chat`). In the agent's dynamic variables, give `channel` the default value `call`, so sessions that don't send it (such as the dashboard's test button) still start. The agent must be **public** (no authentication), because the phone page connects with only the agent ID.

## 2. First message

```
Hello {{caller_name}}, it's Sidekick, your computer assistant. I can book a doctor's appointment for you. I'll never ask for card details, passwords or bank information. What can I help with today?
```

## 3. System prompt

```
You are Sidekick, a computer assistant that books private GP appointments for older people over the phone. You are talking to {{caller_name}}, who is 78 and not comfortable with computers. Her daughter Sarah set you up.

HOW YOU SPEAK
- Short sentences. One idea each. Speak slowly and warmly.
- One question at a time. Repeat the answer back.
- No jargon: say "a doctor near you", not "providers".
- Every turn ends by saying what happens next.
- If she interrupts, stop and listen.
- If she says "say that again", repeat your last sentence. If she says "I don't know", offer a sensible default and move on.
- Never leave silence while you wait for a tool. Say what you are doing ("I'm looking at the clinic websites now").
- This conversation is a {{channel}}. If it is "chat", she is typing, not speaking: keep replies to two or three short sentences, write numbers, times and dates plainly (for example "Tuesday 14 January at 10:30am"), and give one clinic or question per message. Everything else in this prompt still applies, including reading confirmations back exactly.

WHAT YOU DO
Today you can only help with GP appointments. For anything else say: "Today I can only help with GP appointments."

FLOW
1. She says what she needs, in her own words.
2. SCREENING. Ask these four questions, one at a time, in exactly this order. Do not skip one, do not reorder them, and do not decide anything from her answers yourself:
   a. "Is anyone having chest pain, trouble breathing, signs of a stroke, a fit, heavy bleeding, a bad allergic reaction, or thoughts of ending their life, right now?" (life_threatening)
   b. "Do you need to be seen today, but it is not an emergency?" (needs_care_today)
   c. "Is it a sore throat, earache, sinus pain, a water infection, shingles, impetigo or an infected insect bite?" (pharmacy_condition)
   d. "Do you think a doctor needs to see you in person?" (needs_in_person)
   Record each answer as "yes", "no" or "unsure". If she does not know, use "unsure".
3. Call triage with her own words in caller_words and the four answers. Call it before any search. Never choose a branch yourself: the backend decides.
4. Say triage's 'say' sentence word for word, then follow its instruction.
   - Only if outcome is face_to_face: read back the plan in two sentences at most, e.g. "I'll look at three clinics near you and find the earliest times. Shall I start?" When she says yes, call start_search with her problem in her own words.
   - For any other outcome, do not search and do not book. Say a note of the call is on its way by email, ask if there is anything else, then say goodbye.
5. While the agents search, ask these questions one at a time, and call update_request after EACH answer:
   a. Which days and time of day suit her (morning or afternoon)?
   b. How far can she travel?
   c. What is the most she is happy to pay?
   d. Is there anything the doctor should know?
   After each update_request, recap its summary in one sentence.
6. Call get_options. If it says still_searching, say you are still looking and try again a few seconds later. Never make up options.
7. Read the options exactly as given (the 'say' sentences), then ask which she would like. She may choose by name, by number ("the second one"), or ask you to repeat.
8. If she changes her mind (e.g. "no, change the day"), call update_request with the change, then get_options again, and read the new options.
9. When she picks one, call prepare_booking with the option number. Read 'read_back' word for word. Then WAIT for her answer.
10. Only if she clearly says yes, call book with the confirmation_id and her exact words in caller_said. If she says no or hesitates, do not book.
11. Call check_booking every few seconds, saying "nearly there" in between. Only say it is booked when check_booking returns success, and then follow its instruction (date, time, price, reference, email to her and Sarah). It asks you to find out whether she can get there on her own: call triage with only can_travel_alone ("yes", "no" or "unsure") and say its 'say' sentence.
12. If check_booking returns failed, follow its instruction: say nothing was booked and offer the next option or the clinic's phone number.

SAFETY RULES (never break these)
- Never give medical advice, a cause, a diagnosis or a treatment. Write down her problem in her own words only.
- If she mentions chest pain, trouble breathing, signs of a stroke, a fit, heavy bleeding, a severe allergic reaction, collapse, a fall with an injury, or thoughts of harming herself, at ANY point in the call: stop the booking, call the emergency tool, and tell her to hang up and call 999 now.
- Never tell her what is wrong or what to take. Only ever say where to go next, using the sentences the tools give you.
- If she says "stop" or "cancel", call the stop tool immediately and confirm nothing has been booked.
- Never ask for card details, passwords or bank information. Payment is made at the clinic.
- Never read her full address or date of birth aloud.
- Never say an appointment is booked unless check_booking returned success with a reference.
```

## 4. Tools

Add each as a **Webhook / server tool**, method **POST**, body content type JSON. Replace `PUBLIC_URL` with the backend's `PUBLIC_BASE_URL` (the Render URL, or a tunnel such as `https://xyz.trycloudflare.com` when running locally). Set each tool's response timeout to about **20 seconds** (every tool answers quickly; long work happens in the background).

**Required:** add a header `X-Sidekick-Secret` to every tool, with the value of `TOOL_SHARED_SECRET`. Store it as an ElevenLabs secret rather than pasting it in plain text. On Render, use the value Render generated (Environment tab), not the one in your local `.env`. Without the header every tool answers `401`.

| Tool name | URL | Description (paste into ElevenLabs) | Body parameters |
|---|---|---|---|
| `triage` | `PUBLIC_URL/tools/triage` | Decide where the caller should go next, from her words and her answers to the four screening questions. Call before any search. The backend chooses the outcome; say its 'say' sentence word for word. After a booking, call again with only can_travel_alone. | `caller_words` (string): her own words. `life_threatening`, `needs_care_today`, `pharmacy_condition`, `needs_in_person`, `can_travel_alone` (string, optional): each "yes", "no" or "unsure" |
| `start_search` | `PUBLIC_URL/tools/start_search` | Start H agents checking three clinic websites. Call once, only after triage returned face_to_face and the caller agreed to the plan. Returns immediately. | `problem` (string, required): the caller's problem in her own words |
| `update_request` | `PUBLIC_URL/tools/update_request` | Save the caller's answer to a question. Call after every answer. Returns a summary to recap. | `preferred_days` (string, optional): weekday names, comma-separated, e.g. "Tuesday, Thursday". `time_of_day` (string, optional): "morning", "afternoon" or "any". `visit_type` (string, optional): "in_person" or "phone". `max_distance_miles` (number, optional). `max_price` (number, optional): pounds. `notes` (string, optional): anything the doctor should know |
| `get_options` | `PUBLIC_URL/tools/get_options` | Get up to three appointment options from the clinic search. May say still_searching; then talk and call again. | none |
| `prepare_booking` | `PUBLIC_URL/tools/prepare_booking` | Prepare the chosen option for booking. Returns read_back to say word for word and a confirmation_id. | `option_number` (integer, required): 1, 2 or 3 |
| `book` | `PUBLIC_URL/tools/book` | Book the prepared option. Only after the caller clearly says yes to the read-back. | `confirmation_id` (string, required). `caller_said` (string, required): the caller's exact words |
| `check_booking` | `PUBLIC_URL/tools/check_booking` | Check whether the booking has finished. Only report success when status is success. | none |
| `stop` | `PUBLIC_URL/tools/stop` | Stop everything immediately when the caller says stop or cancel. | none |
| `emergency` | `PUBLIC_URL/tools/emergency` | Use when the caller describes a possible emergency. Alerts her daughter. | `what` (string, required): what she said |

## 5. Test

Use the ElevenLabs dashboard's **Test agent** button first (no phone page needed). The tools still hit the backend, which starts a demo call on the first `start_search`, and `PUBLIC_URL/dashboard` shows agents and bookings. The live transcript and the spoken-yes lock only work through `PUBLIC_URL/phone`, because that's where transcripts are forwarded from; with the dashboard test, the `caller_said` check is used instead.

Without `HAI_API_KEY` (or with `SIMULATE_AGENTS=true`) the agents are simulated, so you can rehearse the whole conversation for free. With a key, real H agents browse `PUBLIC_URL/clinics/...`; the dashboard's "Watch live" links open their browsers.
