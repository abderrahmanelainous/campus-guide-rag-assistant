# Campus Guide · Student Q&A

Ask a question in French about admissions, coursework or student life in Casablanca. The assistant searches a collection of university PDFs and streams a response through a Next.js interface.

[Document collection](backend/data) · [FastAPI service](backend/main.py) · [Web client](frontend/ai-chatbot)

## Follow a question

> Quels sont les prérequis pour suivre le cours de machine learning ?

1. The backend splits the PDFs into passages and indexes their embeddings in Chroma.
2. When a question arrives, the service retrieves relevant passages and prepares a prompt using the conversation history.
3. Gemini generates an answer. FastAPI streams it to the client through `POST /api/chat-stream`.

For deadlines and admission rules, check the date and wording of the original university notice.

## Local development

Use a Python environment with FastAPI, Uvicorn, python-dotenv, PyPDF, ChromaDB, LangChain, langchain-community, langchain-text-splitters, langchain-google-genai and google-generativeai. The backend uses legacy LangChain imports and has no pinned dependency set. Check the configured model names against your provider account before indexing.

Set `GEMINI_API_KEY` in the backend environment. Indexing and questions can send document text to the provider. Use documents you are authorized to share.

~~~sh
cd backend
python main.py build
python main.py query "Quels cours sont proposés ?"
python main.py run --host 127.0.0.1
~~~

Check [service health](http://127.0.0.1:8000/health) and [index statistics](http://127.0.0.1:8000/api/stats). In a second terminal, start the client from the repository root.

~~~sh
cd frontend/ai-chatbot
npm ci
npm run dev
~~~
