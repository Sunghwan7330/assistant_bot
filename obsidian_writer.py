import os
import chromadb
from datetime import datetime
from typing import List, Dict, Any
from config import OBSIDIAN_VAULT_PATH, CHROMA_DB_DIR, ensure_directories

ensure_directories()

# Initialize ChromaDB client
chroma_client = chromadb.PersistentClient(path=CHROMA_DB_DIR)
collection = chroma_client.get_or_create_collection(name="obsidian_daily_notes")

def save_raw_chat_log(date_str: str, sender: str, text: str) -> None:
    """
    Appends raw conversation messages to Vault/raw/YYYY-MM-DD.md in real-time.
    """
    raw_dir = os.path.join(OBSIDIAN_VAULT_PATH, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    
    file_path = os.path.join(raw_dir, f"{date_str}.md")
    time_str = datetime.now().strftime("%H:%M:%S")
    
    # Write header if new file
    is_new = not os.path.exists(file_path)
    with open(file_path, "a", encoding="utf-8") as f:
        if is_new:
            f.write(f"# {date_str} Raw Conversation Log\n\n")
        f.write(f"[{time_str}] [{sender.upper()}] {text}\n\n")

def save_daily_note(date_str: str, markdown_content: str) -> str:
    """
    Saves the generated markdown string to Vault/Daily Notes/YYYY-MM-DD.md
    and updates ChromaDB vector index.
    """
    daily_notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    os.makedirs(daily_notes_dir, exist_ok=True)
    
    file_path = os.path.join(daily_notes_dir, f"{date_str}.md")
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(markdown_content)
        
    # Index to ChromaDB for RAG
    index_note_to_chroma(date_str, markdown_content)
    
    return file_path

def index_note_to_chroma(date_str: str, markdown_content: str) -> None:
    """
    Indexes or updates a daily note in ChromaDB for RAG retrieval.
    """
    collection.upsert(
        documents=[markdown_content],
        metadatas=[{"date": date_str, "type": "daily_note"}],
        ids=[f"daily_note_{date_str}"]
    )

def search_rag_memories(query: str, n_results: int = 3) -> List[Dict[str, Any]]:
    """
    Queries past obsidian daily notes stored in ChromaDB.
    """
    if collection.count() == 0:
        return []
        
    results = collection.query(
        query_texts=[query],
        n_results=min(n_results, collection.count())
    )
    
    memories = []
    if results and "documents" in results and results["documents"]:
        docs = results["documents"][0]
        metas = results["metadatas"][0] if "metadatas" in results else [{}] * len(docs)
        for doc, meta in zip(docs, metas):
            memories.append({
                "date": meta.get("date", "Unknown"),
                "content": doc
            })
            
    return memories
