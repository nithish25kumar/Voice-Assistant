# Clinic voice receptionist

Books, reschedules and cancels appointments by voice. LiveKit Agents, Python, SQLite.

## Run
1. Create a project at cloud.livekit.io and copy its URL, API key and secret.
2. Set up:

       python -m venv .venv
       source .venv/bin/activate        # Windows: .venv\Scripts\activate
       pip install -r requirements.txt
       cp .env.example .env             # then fill in the three values

3. `pytest` checks the booking rules.
4. `python agent.py console` talks to it using your laptop mic.
5. `python agent.py dev` connects it to LiveKit Cloud; test it in the Agents Playground.

Try: "I want to see the dentist on Monday morning."

## Limits
- English only. No phone number or human transfer yet.
- Confirmation before booking relies on the prompt, not on code.
- Anyone who knows a phone number can change its appointments (no OTP).
- Demo only: use made-up caller details.
