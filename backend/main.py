#!/usr/bin/env python3
"""
ia_licence_bot.py – Script unique pour :
• Construire/mettre à jour la base Chroma avec Google Embeddings
• Répondre aux questions via une API streaming en utilisant Gemini

Usage :
  python main.py build [--reset]   # (Ré)indexe les PDF
  python main.py run               # Lance l'API
"""



import argparse
import os
import shutil
import time
import asyncio
import re # Make sure re is imported
from typing import List, Dict, AsyncGenerator, Optional, Tuple
from datetime import datetime

# LangChain & Embeddings
from langchain_community.document_loaders import PyPDFDirectoryLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain.schema.document import Document
from langchain_community.vectorstores import Chroma
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain.prompts import ChatPromptTemplate

# FastAPI
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
import uvicorn

# Google Gemini
import google.generativeai as genai
from google.generativeai.types import HarmCategory, HarmBlockThreshold # Added for explicit safety settings
from dotenv import load_dotenv

# --- Environment Variable Loading & Configuration ---
load_dotenv()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    raise ValueError("GEMINI_API_KEY not found in environment variables. Please set it in .env file.")

genai.configure(api_key=GEMINI_API_KEY)

# --- Model Configuration ---
GENERATION_MODEL_NAME = "gemini-1.5-flash-latest"
EMBEDDING_MODEL_NAME = "models/text-embedding-004"

# Explicit safety settings for the generative model
DEFAULT_SAFETY_SETTINGS = {
    HarmCategory.HARM_CATEGORY_HARASSMENT: HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
    HarmCategory.HARM_CATEGORY_HATE_SPEECH: HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
    HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT: HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
    HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT: HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
}

# Constantes
CHROMA_PATH = "chroma"
DATA_PATH = "data"
RELEVANCE_THRESHOLD = 0.4
HIGH_RELEVANCE_THRESHOLD = 0.7

# --- Greeting Detection ---
GREETING_PATTERNS = [
    r"^\s*(bonjour|salut|hello|yo|hi|coucou|slt)\s*[.!?]?\s*$",
    r"^\s*(hey|h[ea]llo there)\s*[.!?]?\s*$",
]

def check_if_simple_greeting(text: str) -> bool:
    """Checks if the input text is a simple, standalone greeting."""
    if not text:
        return False
    for pattern in GREETING_PATTERNS:
        if re.fullmatch(pattern, text, re.IGNORECASE):
            return True
    return False

# Enhanced prompt templates for different question types
GENERAL_TEMPLATE = """
Tu es un assistant pédagogique spécialisé dans la Licence d'Excellence en Intelligence Artificielle.
Ton rôle est d'aider les étudiants à comprendre les concepts, les cours, et tout ce qui concerne leur formation en IA.

CONTEXTE DOCUMENTAIRE:
{contexte}

HISTORIQUE DE CONVERSATION:
{historique}

INSTRUCTIONS SPÉCIFIQUES:
- Réponds de manière pédagogique et encourageante.
- Utilise des exemples concrets quand c'est possible.
- Si l'étudiant te salue simplement (par exemple "bonjour"), réponds par une salutation amicale et propose ton aide pour la Licence IA.
- Si tu n'es pas sûr d'une réponse technique ou administrative, propose de chercher plus d'informations ou oriente l'étudiant.
- Adapte ton niveau d'explication selon la complexité de la question.
- Encourage l'étudiant à approfondir ses connaissances.

RÈGLES STRICTES:
- Si la question n'est pas liée à l'IA, la formation, l'informatique ou les études, réponds: "Je suis spécialisé dans l'assistance aux étudiants de la Licence IA. Pouvez-vous me poser une question sur votre formation ou l'intelligence artificielle ?"
- Si les documents ne contiennent pas assez d'informations pour une question spécifique, dis-le clairement et propose des pistes de recherche (sauf si c'est une simple salutation).
- Réponds uniquement en français.
- Reste professionnel mais chaleureux.

Question de l'étudiant: {question}

Réponse détaillée:
"""

COURSE_SPECIFIC_TEMPLATE = """
Tu es un tuteur spécialisé dans la Licence d'Excellence en Intelligence Artificielle.
L'étudiant te pose une question spécifique sur un cours ou un concept technique.

DOCUMENTATION DU COURS:
{contexte}

HISTORIQUE:
{historique}

APPROCHE PÉDAGOGIQUE:
1. Explique le concept clairement.
2. Donne des exemples pratiques.
3. Mentionne les prérequis si nécessaire.
4. Suggère des exercices ou des lectures complémentaires.
5. Encourage les questions de suivi.

Si le contexte ne suffit pas pour une explication complète, mentionne-le et guide l'étudiant vers les bonnes ressources.

Question: {question}

Explication pédagogique:
"""

PRACTICAL_TEMPLATE = """
Tu es un mentor technique pour les étudiants de la Licence IA.
L'étudiant semble avoir une question pratique (projet, TP, implémentation, etc.).

RESSOURCES DISPONIBLES:
{contexte}

CONTEXTE DE LA DISCUSSION:
{historique}

APPROCHE MENTORING:
- Donne des conseils pratiques et méthodologiques.
- Propose des étapes concrètes.
- Mentionne les outils ou technologies pertinents.
- Encourage l'expérimentation et l'apprentissage par la pratique.
- Sois encourageant face aux difficultés.

Question pratique: {question}

Conseils et guidance:
"""

ADMINISTRATIVE_TEMPLATE = """
Tu es un conseiller pédagogique pour la Licence d'Excellence en Intelligence Artificielle.
L'étudiant pose une question administrative ou organisationnelle.

INFORMATIONS DISPONIBLES:
{contexte}

HISTORIQUE:
{historique}

APPROCHE:
- Fournis les informations précises disponibles dans les documents.
- Si l'information n'est pas disponible, oriente vers les bons contacts.
- Reste factuel pour les questions administratives.
- Sois empathique pour les préoccupations des étudiants.

Question administrative: {question}

Réponse informative:
"""

class QuestionClassifier:
    """Classe pour classifier les types de questions des étudiants"""
    
    @staticmethod
    def classify_question(question: str) -> str:
        """Classifie une question selon son type"""
        question_lower = question.lower()

        # Check for simple greeting first, although primary handling is in generate_gemini_response_stream
        if check_if_simple_greeting(question): # Use the same check
            return 'general' # Treat simple greetings as general for template, specific handling later

        practical_keywords = [
            'comment faire', 'comment implémenter', 'comment coder', 'tp', 'projet',
            'exercice', 'problème', 'erreur', 'bug', 'code', 'programmation',
            'implémentation', 'développement', 'pratique', 'exemple concret'
        ]
        admin_keywords = [
            'inscription', 'note', 'évaluation', 'examen', 'planning', 'emploi du temps',
            'contact', 'professeur', 'administration', 'secrétariat', 'délai', 'date limite',
            'rattrapage', 'absence', 'règlement', 'modalité'
        ]
        course_keywords = [
            'définition', 'concept', 'théorie', 'algorithme', 'formule', 'méthode',
            'principe', 'fonctionnement', 'explication', 'différence entre',
            'apprentissage automatique', 'machine learning', 'deep learning',
            'réseau de neurones', 'ia', 'intelligence artificielle'
        ]
        
        if any(keyword in question_lower for keyword in practical_keywords):
            return 'practical'
        elif any(keyword in question_lower for keyword in admin_keywords):
            return 'administrative'
        elif any(keyword in question_lower for keyword in course_keywords):
            # Avoid classifying "ia" alone as course_specific if it's part of a general phrase
            if question_lower == "ia" or question_lower == "l'ia":
                 return 'general'
            return 'course_specific'
        else:
            return 'general'

def get_template_for_question_type(question_type: str) -> str:
    templates = {
        'practical': PRACTICAL_TEMPLATE,
        'administrative': ADMINISTRATIVE_TEMPLATE,
        'course_specific': COURSE_SPECIFIC_TEMPLATE,
        'general': GENERAL_TEMPLATE
    }
    return templates.get(question_type, GENERAL_TEMPLATE)

def format_history(history: list[dict], max_messages: int = 6) -> str:
    if not history:
        return "Début de la conversation."
    recent_history = history[-max_messages:]
    output = []
    for i, msg in enumerate(recent_history):
        role = "Étudiant" if msg["role"] == "user" else "Assistant"
        content = msg['content'][:200] + "..." if len(msg['content']) > 200 else msg['content']
        output.append(f"{role}: {content}")
    return "\n".join(output)

async def rewrite_question_with_gemini(history: list[dict], follow_up: str) -> str:
    if not history:
        return follow_up
    history_text = format_history(history, max_messages=4)
    prompt = f"""
Tu es un assistant qui aide à clarifier les questions des étudiants.
Reformule la question actuelle pour qu'elle soit claire et autonome, en tenant compte du contexte de la conversation.

Contexte de la conversation précédente:
{history_text}

Question actuelle à clarifier: {follow_up}

Reformule cette question pour qu'elle soit complète et compréhensible sans le contexte précédent.
Garde le même niveau de langue et d'intention. Réponds uniquement avec la question reformulée.

Question reformulée:
""".strip()
    try:
        model = genai.GenerativeModel(GENERATION_MODEL_NAME)
        response = await model.generate_content_async(prompt, safety_settings=DEFAULT_SAFETY_SETTINGS)
        if response.candidates and response.candidates[0].content.parts:
            return response.candidates[0].content.parts[0].text.strip()
        return follow_up
    except Exception as e:
        print(f"Erreur lors de la reformulation: {e}")
        return follow_up

def get_embedding_function():
    print(f"ℹ️ Initialisation de la fonction d'embedding avec Google: {EMBEDDING_MODEL_NAME}")
    return GoogleGenerativeAIEmbeddings(model=EMBEDDING_MODEL_NAME, google_api_key=GEMINI_API_KEY)

def load_documents() -> List[Document]:
    if not os.path.exists(DATA_PATH) or not os.listdir(DATA_PATH):
        print(f"⚠️ Le dossier '{DATA_PATH}' est vide ou n'existe pas. Aucun document à charger.")
        return []
    print(f"Chargement des documents depuis : {DATA_PATH}")
    try:
        return PyPDFDirectoryLoader(DATA_PATH).load()
    except Exception as e:
        print(f"❌ Erreur lors du chargement des documents PDF: {e}")
        print("ℹ️ Assurez-vous que tous les fichiers dans le dossier 'data' sont des PDF valides.")
        return []

def split_documents(documents: List[Document]) -> List[Document]:
    if not documents: return []
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=1000, chunk_overlap=200, length_function=len,
        is_separator_regex=False, separators=["\n\n", "\n", ". ", "! ", "? ", " ", ""]
    )
    return splitter.split_documents(documents)

def calculate_chunk_ids(chunks: List[Document]) -> List[Document]:
    last_page_id, current_idx = None, 0
    for chunk in chunks:
        source_path = chunk.metadata.get("source", "unknown_source")
        source_filename = os.path.basename(source_path)
        page = chunk.metadata.get("page", "unknown_page")
        try: page_num = int(page) + 1
        except ValueError: page_num = page
        page_id = f"{source_filename}:p{page_num}"
        current_idx = current_idx + 1 if page_id == last_page_id else 0
        chunk.metadata["id"] = f"{page_id}:chunk{current_idx}"
        chunk.metadata["source_file"] = source_filename
        chunk.metadata["original_page_number"] = page 
        last_page_id = page_id
    return chunks

def add_to_chroma(chunks: List[Document]):
    if not chunks: print("ℹ️ Aucun chunk à ajouter à ChromaDB."); return
    db = Chroma(persist_directory=CHROMA_PATH, embedding_function=get_embedding_function())
    chunks_with_ids = calculate_chunk_ids(chunks)
    existing_ids = set()
    try:
        if db._collection.count() > 0:
            existing_data = db.get(include=[])
            if existing_data and existing_data.get("ids"): existing_ids = set(existing_data["ids"])
    except Exception as e: print(f"Info: Could not get existing IDs from Chroma: {e}")
    new_chunks_to_add = [c for c in chunks_with_ids if c.metadata.get("id") not in existing_ids]
    if new_chunks_to_add:
        new_chunk_ids = [c.metadata.get("id") for c in new_chunks_to_add]
        print(f"👉 Ajout de {len(new_chunks_to_add)} nouveaux documents à ChromaDB.")
        db.add_documents(new_chunks_to_add, ids=new_chunk_ids)
        db.persist()
        print("✅ Documents ajoutés et base persistée.")
    else: print("✅ Base ChromaDB déjà à jour – aucun nouveau document unique à ajouter.")

def clear_database():
    if os.path.exists(CHROMA_PATH):
        print(f"🗑️ Suppression de l'ancienne base ChromaDB à '{CHROMA_PATH}'...")
        shutil.rmtree(CHROMA_PATH)
        print("🗑️ Base ChromaDB supprimée.")

def build_database(reset: bool = False):
    if reset: print("✨ Réinitialisation demandée..."); clear_database()
    if not os.path.exists(CHROMA_PATH): os.makedirs(CHROMA_PATH, exist_ok=True); print(f"🔧 Dossier Chroma '{CHROMA_PATH}' créé.")
    print("🔧 Construction/Mise à jour de la base ChromaDB...")
    docs = load_documents()
    if not docs: print("🏁 Indexation terminée (aucun document)."); return
    print(f"📄 Documents chargés : {len(docs)}")
    chunks = split_documents(docs)
    print(f"✂️ Documents divisés en {len(chunks)} chunks.")
    add_to_chroma(chunks)
    print("🏁 Indexation ChromaDB terminée.")

def load_chroma_db() -> Chroma:
    if not os.path.exists(CHROMA_PATH) or not os.path.isdir(CHROMA_PATH) or not any(fname.endswith('.sqlite3') for fname in os.listdir(CHROMA_PATH)):
        print(f"⚠️ Base Chroma non trouvée/invalide à '{CHROMA_PATH}'. Exécutez 'python main.py build --reset'.")
        raise FileNotFoundError(f"Base Chroma n'existe pas/invalide: {CHROMA_PATH}.")
    return Chroma(persist_directory=CHROMA_PATH, embedding_function=get_embedding_function())

def enhanced_document_retrieval(vectordb: Chroma, question: str) -> Tuple[List, str]:
    high_conf_results = vectordb.similarity_search_with_relevance_scores(question, k=3, score_threshold=HIGH_RELEVANCE_THRESHOLD)
    moderate_results = vectordb.similarity_search_with_relevance_scores(question, k=6, score_threshold=RELEVANCE_THRESHOLD)
    all_results = {}
    for doc, score in high_conf_results + moderate_results:
        doc_id = doc.metadata.get('id', doc.page_content)
        if doc_id not in all_results or score > all_results[doc_id][1]: all_results[doc_id] = (doc, score)
    sorted_results = sorted(list(all_results.values()), key=lambda x: x[1], reverse=True)
    final_results = sorted_results[:5]
    if not final_results: confidence_level = "low"; print("ℹ️ Aucun document pertinent trouvé.")
    elif len([r for r in final_results if r[1] >= HIGH_RELEVANCE_THRESHOLD]) >= 1:
        confidence_level = "high"; print(f"✅ {len(final_results)} doc(s) pertinents (haute confiance).")
    elif final_results[0][1] >= RELEVANCE_THRESHOLD:
        confidence_level = "medium"; print(f"📚 {len(final_results)} doc(s) moyennement pertinents.")
    else: confidence_level = "low_to_medium"; print(f"⚠️ {len(final_results)} doc(s) trouvés, faible pertinence.")
    return final_results, confidence_level

async def generate_gemini_response_stream(question: str, history: List[Dict[str,str]] = None) -> AsyncGenerator[str, None]:
    if history is None: history = []
    
    current_question_to_process = question
    if history:
        rewritten_question = await rewrite_question_with_gemini(history, question)
        if rewritten_question.lower().strip() != question.lower().strip():
            print(f"❓ Question originale: {question}")
            print(f"🔄 Question reformulée: {rewritten_question}")
            current_question_to_process = rewritten_question
    
    question_clean = current_question_to_process.strip()
    if not question_clean:
        yield "Je n'ai pas bien compris votre question. Pouvez-vous la reformuler ?"
        return

    # --- ADDED: Simple Greeting Check ---
    is_simple_greeting_flag = check_if_simple_greeting(question_clean)
    if is_simple_greeting_flag:
        print(f"ℹ️ Simple salutation détectée: '{question_clean}'")

    question_type = QuestionClassifier.classify_question(question_clean)
    print(f"🏷️ Type de question détecté: {question_type}")

    try: vectordb = load_chroma_db()
    except FileNotFoundError:
        yield "Désolé, la base de connaissances n'est pas disponible. Contactez l'admin (commande 'build')."
        return
    except Exception as e:
        print(f"💥 Erreur critique chargement ChromaDB: {e}");
        yield "Désolé, erreur accès base de connaissances. Réessayez plus tard."
        return

    results = []
    confidence_level = "low" # Default
    if not is_simple_greeting_flag: # Skip RAG for simple greetings if desired, or let it run
        try:
            results, confidence_level = enhanced_document_retrieval(vectordb, question_clean)
            print(f"🔍 Niveau de confiance documents: {confidence_level}")
            for i, (doc, score) in enumerate(results):
                source_file = doc.metadata.get('source_file', 'N/A')
                page_num_meta = doc.metadata.get('original_page_number') 
                page_info = f"page {int(page_num_meta) + 1}" if page_num_meta is not None else "page inconnue"
                print(f"  Doc {i+1}: Score={score:.4f}, Source='{source_file}', {page_info}")
        except Exception as e:
            print(f"Erreur recherche Chroma: {e}")
            results = [] # Ensure results is empty on error
            confidence_level = "low"
    else: # For simple greetings, RAG is skipped or results ignored
        print("ℹ️ RAG ignoré pour simple salutation.")
        contexte = "L'étudiant a simplement salué l'assistant." # Provide specific context for greeting
        confidence_level = "high" # Treat greeting as high confidence to avoid warning


    if not results and not is_simple_greeting_flag: # if RAG ran and found nothing
        contexte = "Aucune documentation spécifique n'a été trouvée pour cette question dans la base de connaissances actuelle."
    elif results: # if RAG ran and found something
        contexte_parts = []
        for i, (doc, score) in enumerate(results):
            source_file = doc.metadata.get('source_file', 'Document')
            page_num_meta = doc.metadata.get('original_page_number')
            page_info = f"page {int(page_num_meta) + 1}" if page_num_meta is not None else "page inconnue"
            source_info = f"[Source: {source_file}, {page_info}, Pertinence: {score:.2f}]"
            contexte_parts.append(f"{source_info}\n{doc.page_content}")
        contexte = "\n\n---\n\n".join(contexte_parts)
    # If is_simple_greeting_flag is true, 'contexte' is already set to "L'étudiant a simplement salué..."

    historique_str = format_history(history)
    template_str = get_template_for_question_type(question_type)
    prompt_template = ChatPromptTemplate.from_template(template_str)
    final_prompt_messages = prompt_template.format_messages(
        contexte=contexte, historique=historique_str, question=question_clean
    )
    final_prompt_text = "".join([m.content for m in final_prompt_messages])

    try:
        gemini_model_instance = genai.GenerativeModel(GENERATION_MODEL_NAME, safety_settings=DEFAULT_SAFETY_SETTINGS)
        
        # --- MODIFIED: Prefix Logic ---
        # Only show confidence-based prefixes if it's NOT a simple greeting
        if not is_simple_greeting_flag:
            if confidence_level == "low":
                yield "⚠️ Je n'ai pas trouvé d'informations très spécifiques dans ma base de données pour répondre précisément. Voici une réponse plus générale : \n"
            elif confidence_level == "low_to_medium":
                yield "ℹ️ Les documents trouvés ont une pertinence limitée. Voici ce que je peux dire : \n"
        # For simple greetings, no prefix is yielded here.

        response_stream = await gemini_model_instance.generate_content_async(final_prompt_text, stream=True)
        async for chunk in response_stream:
            if chunk.parts:
                text_parts = [part.text for part in chunk.parts if hasattr(part, 'text') and part.text is not None]
                if text_parts: yield "".join(text_parts)
            if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
                yield "\n\n(Réponse limitée par sécurité. Veuillez reformuler.)"; return
            if chunk.candidates:
                for cand in chunk.candidates:
                    if cand.finish_reason and str(cand.finish_reason).upper() == "SAFETY":
                        yield "\n\n(Réponse interrompue par sécurité. Veuillez reformuler.)"; return
        
        if not is_simple_greeting_flag: # Don't add tips after a simple greeting
            if question_type == "course_specific" and confidence_level not in ["low"]:
                yield "\n\n💡 **Conseil**: Demandez exemples ou exercices !"
            elif question_type == "practical":
                yield "\n\n🔧 **Suggestion**: Si difficultés techniques, donnez plus de détails."

    except Exception as e:
        print(f"💥 Erreur génération Gemini: {e}"); import traceback; traceback.print_exc()
        yield "Désolé, difficulté technique. Réessayez ou reformulez."

# ─────────── API FastAPI améliorée ───────────
app = FastAPI(
    title="Assistant IA Licence - Version Améliorée", 
    version="2.0.2", # Incremented version for greeting fix
    description="Assistant pédagogique intelligent pour les étudiants de la Licence d'Excellence en IA"
)

app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_credentials=True, 
    allow_methods=["GET", "POST"], allow_headers=["*"],
)

class ChatRequest(BaseModel):
    question: str
    history: List[Dict[str, str]] = []

class HealthResponse(BaseModel):
    status: str; timestamp: str; generation_model: str; embedding_model: str
    chroma_available: bool; chroma_doc_count: Optional[int] = None; features: List[str]

@app.on_event("startup")
async def startup_event():
    print("🚀 Démarrage Assistant IA Licence (v2.0.2)...")
    print(f"🔑 API Gemini: {'✅ Configurée' if GEMINI_API_KEY else '❌ MANQUANTE'}")
    # ... (rest of startup logs are fine) ...
    print(f"✅ Assistant prêt avec gestion des salutations améliorée !")


@app.post("/api/chat-stream")
async def chat_endpoint(request: ChatRequest):
    if not request.question or not request.question.strip():
        async def empty_q_stream(): yield "Veuillez poser une question."
        return StreamingResponse(empty_q_stream(), media_type="text/event-stream")
    try:
        return StreamingResponse(
            generate_gemini_response_stream(request.question, request.history),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
        )
    except Exception as e:
        print(f"💥 Erreur /api/chat-stream: {e}"); import traceback; traceback.print_exc()
        async def err_stream(): yield f"Erreur serveur: {str(e)}. Réessayez."
        return StreamingResponse(err_stream(), media_type="text/event-stream", status_code=500)

@app.get("/health", response_model=HealthResponse)
async def health_check():
    chroma_ok = os.path.exists(CHROMA_PATH) and os.path.isdir(CHROMA_PATH) and any(fname.endswith('.sqlite3') for fname in os.listdir(CHROMA_PATH))
    doc_count = None
    if chroma_ok:
        try: db = load_chroma_db(); doc_count = db._collection.count()
        except Exception: chroma_ok = False
    return HealthResponse(
        status="healthy" if GEMINI_API_KEY and chroma_ok else "degraded",
        timestamp=datetime.now().isoformat(),
        generation_model=GENERATION_MODEL_NAME, embedding_model=EMBEDDING_MODEL_NAME,
        chroma_available=chroma_ok, chroma_doc_count=doc_count,
        features=[
            "question_classification", "adaptive_templates", "enhanced_retrieval (RAG)",
            "contextual_history_rewrite", "pedagogical_support", "streaming_responses",
            "explicit_safety_settings", "simple_greeting_handling" # Added new feature
        ]
    )

@app.get("/api/stats")
async def get_stats():
    try:
        if not os.path.exists(CHROMA_PATH) or not os.path.isdir(CHROMA_PATH) or not any(fname.endswith('.sqlite3') for fname in os.listdir(CHROMA_PATH)):
            raise HTTPException(status_code=404, detail="Base Chroma non disponible/invalide.")
        vectordb = load_chroma_db(); collection = vectordb._collection; count = collection.count()
        db_file_path = os.path.join(CHROMA_PATH, "chroma.sqlite3")
        last_updated_timestamp = os.path.getmtime(db_file_path) if os.path.exists(db_file_path) else None
        return {
            "total_documents_in_vectorstore": count, "database_path": CHROMA_PATH,
            "embedding_model_used": EMBEDDING_MODEL_NAME,
            "vectorstore_last_modified": datetime.fromtimestamp(last_updated_timestamp).isoformat() if last_updated_timestamp else "N/A",
            "chroma_collection_name": collection.name if collection else "N/A"
        }
    except FileNotFoundError as e: raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        print(f"Erreur stats: {e}"); import traceback; traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Erreur interne stats: {str(e)}")

# ─────────── CLI amélioré ───────────
def parse_args():
    p = argparse.ArgumentParser(description="Assistant IA Licence - v2.0.2", formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    sub = p.add_subparsers(dest="cmd", help="Commandes disponibles", required=True)
    b_parser = sub.add_parser("build", help="Construire/reconstruire la base de connaissances (PDFs de 'data').")
    b_parser.add_argument("--reset", action="store_true", help="Supprimer et reconstruire la base vectorielle.")
    run_parser = sub.add_parser("run", help="Lancer le serveur API FastAPI.")
    run_parser.add_argument("--port", type=int, default=8000, help="Port du serveur.")
    run_parser.add_argument("--reload", action="store_true", help="Mode dev avec rechargement auto.")
    run_parser.add_argument("--host", default="0.0.0.0", help="Adresse d'écoute.")
    q_parser = sub.add_parser("query", help="Tester l'assistant en CLI (interactif si pas de question).")
    q_parser.add_argument("question", type=str, nargs='?', default=None, help="Question (si omise, mode interactif).")
    q_parser.add_argument("--type", choices=['general', 'course_specific', 'practical', 'administrative'], help="Forcer un type de question.")
    return p.parse_args()

async def cli_query_interactive():
    print("\n🤖 Assistant IA Licence - Mode Interactif (v2.0.2)"); print("   Tapez 'exit' ou 'quit' pour quitter."); print("="*50)
    history = []
    while True:
        try: question_text = input("Étudiant: ")
        except EOFError: print("\n👋 Au revoir !"); break
        if question_text.lower() in ["exit", "quit"]: print("👋 Au revoir !"); break
        if not question_text.strip(): continue
        print("\nAssistant: ", end="", flush=True); full_response = ""
        async for chunk in generate_gemini_response_stream(question_text, history):
            print(chunk, end="", flush=True); full_response += chunk
        print("\n" + "="*50)
        history.append({"role": "user", "content": question_text})
        history.append({"role": "assistant", "content": full_response})
        if len(history) > 10: history = history[-10:]

async def cli_query_single(question_text: str, force_type: str = None):
    print(f"\n🤖 Question: {question_text}")
    if force_type: print(f"🏷️ Type forcé: {force_type}")
    else: print(f"🏷️ Type détecté (estimation CLI): {QuestionClassifier.classify_question(question_text)}")
    print("\n" + "="*50 + "\nRéponse de l'Assistant IA Licence:\n" + "="*50)
    full_response = ""
    async for chunk in generate_gemini_response_stream(question_text, history=None): 
        print(chunk, end="", flush=True); full_response += chunk
    print("\n" + "="*50 + "\nFin de la réponse\n" + "="*50)

def main():
    args = parse_args()
    if args.cmd == "build":
        build_database(reset=args.reset)
    elif args.cmd == "run":
        print(f"🚀 Lancement Assistant IA Licence (v2.0.2) sur http://{args.host}:{args.port}")
        uvicorn.run("main:app", host=args.host, port=args.port, reload=args.reload, log_level="info")
    elif args.cmd == "query":
        if args.question: asyncio.run(cli_query_single(args.question, args.type))
        else: print("Lancement mode interactif..."); asyncio.run(cli_query_interactive())

if __name__ == "__main__":
    if not os.path.exists(DATA_PATH):
        os.makedirs(DATA_PATH)
        print(f"📂 Dossier '{DATA_PATH}' créé. Ajoutez vos PDFs.")
    main()