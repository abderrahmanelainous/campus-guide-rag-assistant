// src/lib/clients/streamChatClient.ts

import { Message, MessageRole } from "@/lib/types"; // Assuming MessageRole is 'user' | 'assistant'
import { generateUUID } from "@/lib/utils";

// Define the expected structure for history items
interface HistoryItem {
  role: MessageRole; // Use MessageRole if defined, otherwise 'user' | 'assistant'
  content: string;
}

interface StreamChatParams {
  inputContent: string;
  history: HistoryItem[]; // <<< ADDED HISTORY PARAMETER
  setIsLoading: (loading: boolean) => void;
  append: (message: Message) => Promise<string | null | undefined>;
}

export const streamChat = async ({
  inputContent,
  history, // <<< ADDED HISTORY PARAMETER
  setIsLoading,
  append,
}: StreamChatParams) => {
  setIsLoading(true);

  try {
    // console.log("Sending to API:", { question: inputContent, history }); // For debugging
    const response = await fetch("http://localhost:8000/api/chat-stream", { // Ensure this URL is correct
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        question: inputContent,
        history: history, // <<< ADDED HISTORY TO THE REQUEST BODY
      }),
    });

    if (!response.ok) {
      let errorDetail = "Request failed";
      try {
        const errorData = await response.json();
        errorDetail = errorData.detail || `Request failed with status ${response.status}`;
      } catch (e) {
        errorDetail = `Request failed with status ${response.status}: ${await response.text()}`;
      }
      console.error("API Error:", errorDetail);
      throw new Error(errorDetail);
    }

    const reader = response.body?.getReader();
    if (!reader) throw new Error("No reader available to process the stream.");

    let assistantMessageId = generateUUID(); // ID for the entire assistant's streamed response
    let firstChunk = true;

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      const chunk = new TextDecoder().decode(value);
      
      // On the first chunk, we create a new message.
      // On subsequent chunks, we append to the existing message.
      // The `append` function in `chat.tsx` handles this logic.
      await append({
        id: assistantMessageId, // Use the same ID for all chunks of this assistant message
        content: chunk,
        role: "assistant",
      });
      firstChunk = false;
    }
  } catch (error: any) {
    console.error("Streaming error details:", error);
    await append({
      id: generateUUID(),
      content: `Désolé, une erreur s'est produite: ${error.message || "Veuillez réessayer."}`,
      role: "assistant",
    });
  } finally {
    setIsLoading(false);
  }
};