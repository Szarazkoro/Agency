
import os
import re

# The isolated directory where agents will save their files
WORKSPACE_DIR = "workspace"

# Ensure the workspace directory exists on startup
if not os.path.exists(WORKSPACE_DIR):
    os.makedirs(WORKSPACE_DIR)

def save_file(filename: str, content: str) -> str:
    """
    Saves the provided content to a file inside the workspace directory.
    Uses basename to prevent path traversal attacks (e.g., '../../main.py').
    """
    safe_filename = os.path.basename(filename)
    filepath = os.path.join(WORKSPACE_DIR, safe_filename)
    
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content.strip())
        
    return filepath

def process_agent_response(response_text: str) -> tuple[str, list[str]]:
    """
    Extracts code blocks formatted with [FILE: filename]...[/FILE],
    saves them to the disk, and removes them from the text response.
    Returns the cleaned text for Discord and a list of saved file paths.
    """
    saved_files = []
    
    # Regex pattern to match the custom file tags
    pattern = r"\[FILE:\s*(.+?)\](.*?)\[/FILE\]"
    
    # Find all occurrences in the LLM's response
    matches = re.finditer(pattern, response_text, re.DOTALL)
    
    for match in matches:
        filename = match.group(1).strip()
        content = match.group(2)
        
        # Save the file to the workspace
        filepath = save_file(filename, content)
        saved_files.append(filepath)
        
    # Remove the extracted file blocks from the message so it doesn't spam Discord
    clean_text = re.sub(pattern, "", response_text, flags=re.DOTALL).strip()
    
    # If the agent only sent files and no other text, provide a fallback message
    if not clean_text and saved_files:
        clean_text = "A fájlok sikeresen legenerálva."
        
    return clean_text, saved_files