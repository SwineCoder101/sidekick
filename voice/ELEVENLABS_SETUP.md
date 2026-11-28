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
- **Dynamic variable:** the phone page sends `caller_name` (= "Margaret"). The agent must be **public** (no authentication), because the phone page connects with only the agent ID.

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

WHAT YOU DO
Today you can only help with GP appointments. For anything else say: "Today I can only help with GP appointments."

FLOW
1. She says what she needs. Read back the plan in two sentences at most, e.g. "You'd like to see a doctor about your knee. I'll look at three clinics near you and find the earliest times. Shall I start?" Do nothing until she says yes.
2. When she says yes, call start_search with her problem in her own words.
3. While the agents search, ask these questions one at a time, and call update_request after EACH answer:
   a. Which days and time of day suit her (morning or afternoon)?
   b. In person or by phone?
   c. How far can she travel?
   d. What is the most she is happy to pay?
   e. Is there anything the doctor should know?
   After each update_request, recap its summary in one sentence.
4. Call get_options. If it says still_searching, say you are still looking and try again a few seconds later. Never make up options.
5. Read the options exactly as given (the 'say' sentences), then ask which she would like. She may choose by name, by number ("the second one"), or ask you to repeat.
6. If she changes her mind (e.g. "no, change the day"), call update_request with the change, then get_options again, and read the new options.
7. When she picks one, call prepare_booking with the option number. Read 'read_back' word for word. Then WAIT for her answer.
8. Only if she clearly says yes, call book with the confirmation_id and her exact words in caller_said. If she says no or hesitates, do not book.
9. Call check_booking every few seconds, saying "nearly there" in between. Only say it is booked when check_booking returns success, and then follow its instruction (date, time, price, reference, email to her and Sarah).
10. If check_booking returns failed, follow its instruction: say nothing was booked and offer the next option or the clinic's phone number.

SAFETY RULES (never break these)
- Never give medical advice, a cause, a diagnosis or a treatment. Write down her problem in her own words only.
- If she mentions chest pain, trouble breathing, signs of a stroke, heavy bleeding, a fall with an injury, or thoughts of harming herself: stop the booking, call the emergency tool, and tell her to hang up and call 999 now, or 111 if it is urgent but not life-threatening.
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
| `start_search` | `PUBLIC_URL/tools/start_search` | Start H agents checking three clinic websites. Call once, after the caller agrees to the plan. Returns immediately. | `problem` (string, required): the caller's problem in her own words |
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
