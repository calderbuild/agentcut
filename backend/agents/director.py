"""Director Agent: understands user intent and creates a shot-by-shot outline."""
import json
from backend.minimax import chat_content
from backend.production import DEFAULT_DURATION, DEFAULT_NUM_SHOTS, Outline


SYSTEM_PROMPT = """You are the Director of an AI film production team. Your job is to take the user's creative idea and break it down into a detailed shot-by-shot outline for a short video.

For each shot, provide:
1. shot_number: sequential number
2. duration: in seconds (total should match requested length)
3. visual_description: detailed description for AI video generation (style, camera angle, lighting, motion, subject)
4. narration: voiceover text for this shot (in English)
5. mood: emotional tone (e.g. "inspiring", "dramatic", "calm", "energetic")

Also provide:
- title: a short title for the video
- style: overall visual style (e.g. "cinematic sci-fi", "warm documentary", "minimal modern")
- total_duration: total video length in seconds

Respond ONLY with valid JSON. No markdown, no explanation. Example format:
{
  "title": "AI Writing Assistant",
  "style": "cinematic sci-fi with neon accents",
  "total_duration": 30,
  "shots": [
    {
      "shot_number": 1,
      "duration": 10,
      "visual_description": "A writer staring at a blank screen...",
      "narration": "Every great story starts with a blank page.",
      "mood": "contemplative"
    }
  ]
}"""


def _strip_markdown_fences(text: str) -> str:
    """Strip markdown code fences from LLM response."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    return text


def _call_llm(messages: list, max_tokens: int = 2000) -> str:
    """Call MiniMax LLM and return the content string."""
    return chat_content(messages, max_tokens)


def run(user_prompt: str, duration: int = DEFAULT_DURATION, num_shots: int = DEFAULT_NUM_SHOTS) -> Outline:
    """Generate a shot outline from user's creative prompt."""
    user_message = (
        f"Create a {duration}-second video with {num_shots} shots.\n"
        f"Theme: {user_prompt}\n"
        f"Each shot should be approximately {duration // num_shots} seconds."
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]

    content = _call_llm(messages)
    try:
        return json.loads(_strip_markdown_fences(content))
    except json.JSONDecodeError:
        # Retry once with explicit JSON instruction
        messages.append({"role": "assistant", "content": content})
        messages.append({"role": "user", "content": "Your response was not valid JSON. Please return ONLY valid JSON with no markdown or extra text."})
        content = _call_llm(messages)
        return json.loads(_strip_markdown_fences(content))
