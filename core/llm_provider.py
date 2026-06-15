
from core.config import GEMINI_API_KEY, GROQ_API_KEY, DEEPSEEK_API_KEY

# Initialize clients only if their API keys are provided
gemini_client = None
if GEMINI_API_KEY:
    from google import genai
    from google.genai import types
    gemini_client = genai.Client(api_key=GEMINI_API_KEY)

groq_client = None
if GROQ_API_KEY:
    from groq import AsyncGroq
    groq_client = AsyncGroq(api_key=GROQ_API_KEY)

deepseek_client = None
if DEEPSEEK_API_KEY:
    from openai import AsyncOpenAI
    # DeepSeek uses an OpenAI-compatible endpoint
    deepseek_client = AsyncOpenAI(api_key=DEEPSEEK_API_KEY, base_url="https://api.deepseek.com")

async def generate_content(provider: str, model_name: str, system_prompt: str, prompt: str) -> str:
    """
    Routes the generation request to the specified LLM provider.
    """
    provider = provider.lower()
    
    if provider == "google":
        if not gemini_client:
            raise ValueError("GEMINI_API_KEY is not set.")
        response = await gemini_client.aio.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=system_prompt)
        )
        return response.text

    elif provider == "groq":
        if not groq_client:
            raise ValueError("GROQ_API_KEY is not set.")
        response = await groq_client.chat.completions.create(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ],
            model=model_name,
        )
        return response.choices[0].message.content

    elif provider == "deepseek":
        if not deepseek_client:
            raise ValueError("DEEPSEEK_API_KEY is not set.")
        response = await deepseek_client.chat.completions.create(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ],
            model=model_name,
        )
        return response.choices[0].message.content

    else:
        raise ValueError(f"Unsupported LLM provider: {provider}")