// src/components/chat.tsx

"use client";

import { ChatInput } from "@/components/chat-input";
import { Message } from "@/lib/types"; // Ensure MessageRole is part of Message or defined separately
import { fillMessageParts, generateUUID } from "@/lib/utils";
import { useCallback, useEffect, useRef, useState } from "react";
import useSWR from "swr";
import ChatMessage from "./chat-message";
import { streamChat } from "@/lib/clients/streamChatClient"; // Assuming this is your Gemini client
import { useChatHistory } from "@/components/chat-history-context";
// import { usePathname, useRouter } from "next/navigation"; // Not directly used in the snippet provided for history

// Define HistoryItem if not already available from types
// (Matches the one in streamChatClient)
interface HistoryItem {
  role: 'user' | 'assistant'; // Or your MessageRole type if more specific (e.g., 'model' for Gemini)
  content: string;
}


export function Chat({ id }: { id: string }) {
  // const router = useRouter(); // Not directly used for history logic here
  // const pathname = usePathname(); // Not directly used for history logic here
  const { addChat } = useChatHistory();
  
  const addedToHistoryRef = useRef(false); // To track if chat was added to history sidebar
  
  const initialInput = "";
  const [inputContent, setInputContent] = useState<string>(initialInput);
  const [isLoading, setIsLoading] = useState<boolean>(false);

  // SWR hook for managing messages state
  const { data: swrMessages, mutate } = useSWR<Message[]>([id, "messages"], null, {
    fallbackData: [], // Initial data is an empty array
  });

  // Use a ref to always have the latest messages for functions not directly in SWR's scope
  // This helps avoid stale closures in callbacks like `append`
  const messagesRef = useRef<Message[]>(swrMessages || []);
  useEffect(() => {
    messagesRef.current = swrMessages || [];
  }, [swrMessages]);

  // Function to update messages in SWR cache and messagesRef
  const setMessages = useCallback(
    (newMessagesOrCallback: Message[] | ((currentMessages: Message[]) => Message[])) => {
      let newMessages: Message[];
      if (typeof newMessagesOrCallback === "function") {
        // Pass the ref's current value to the callback to ensure it has the latest state
        newMessages = newMessagesOrCallback(messagesRef.current);
      } else {
        newMessages = newMessagesOrCallback;
      }

      // Assuming fillMessageParts is for UI enrichment (e.g., markdown parsing placeholders)
      // If your Message type from Gemini is different, adjust this
      const messagesWithParts = fillMessageParts(newMessages);
      mutate(messagesWithParts, false); // Update SWR cache without revalidation
      messagesRef.current = messagesWithParts; // Keep the ref in sync
    },
    [mutate] // messagesRef should not be a dependency here to avoid re-creating setMessages often
  );

  // Function to append a new message or update the last assistant message (for streaming)
  const append = useCallback(
    async (message: Message) => {
      return new Promise<string | null | undefined>((resolve) => {
        setMessages((currentMessages) => {
          const lastMessage = currentMessages[currentMessages.length - 1];

          // If the new message is from the assistant and the last message was also from the assistant (and same ID), append content
          if (
            lastMessage?.role === "assistant" && // Or 'model' for Gemini
            message.role === "assistant" &&    // Or 'model' for Gemini
            lastMessage.id === message.id       // Important for appending to the same streaming message
          ) {
            const updatedMessage = {
              ...lastMessage,
              content: lastMessage.content + message.content,
            };
            resolve(updatedMessage.content);
            return [...currentMessages.slice(0, -1), updatedMessage];
          } else {
            // Add a new message (either user message or the first chunk of an assistant message)
            resolve(message.content);
            return [...currentMessages, message];
          }
        });
      });
    },
    [setMessages]
  );
 
  // Function to handle suggested actions: appends user message and triggers LLM response
  const appendAndTrigger = useCallback(
    async (message: Message) => { // `message` here is the user's content from a suggested action
      const userQuestionContent: string = message.content;
      
      // Add to history sidebar if it's the first message of a new chat
      if (messagesRef.current.length === 0 && !addedToHistoryRef.current) {
        addedToHistoryRef.current = true;
        addChat({ // Assuming addChat is from useChatHistory context
          title: userQuestionContent.substring(0, 30) + (userQuestionContent.length > 30 ? "..." : ""),
          preview: userQuestionContent.substring(0, 100),
        });
      }
      
      // Append the user's message (from suggested action) to UI
      await append(message); 
      // messagesRef.current now contains this newly appended user message.

      // Prepare history for the API call
      // History should be all messages *before* the current user message (message.id)
      const historyForAPI: HistoryItem[] = messagesRef.current
        .filter(msg => msg.id !== message.id) // Exclude the current user's message just added
        .map(msg => ({
          role: msg.role === 'user' ? 'user' : 'assistant', // Adjust 'assistant' to 'model' if Gemini uses that
          content: msg.content,
        }));
      
      // Call your LLM streaming function (e.g., with Gemini client)
      return await streamChat({ // Ensure streamChat is adapted for Gemini
        inputContent: userQuestionContent, // The content of the suggested action
        history: historyForAPI,            // Pass the prepared history
        setIsLoading,                      // To show loading indicators
        append                             // To append streamed chunks
      });
    },
    [setIsLoading, append, addChat /* messagesRef is indirectly used via append and its own effect */]
  );

  // Function to handle form submission (when user types and presses Enter/Send)
  const handleSubmit = useCallback(
    async (event?: { preventDefault?: () => void }) => {
      event?.preventDefault?.(); // Prevent default form submission if it's an event

      const trimmedInput = inputContent.trim();
      if (!trimmedInput) return; // Don't submit empty messages

      const userQuestionContent = trimmedInput; // Capture current input

      // Create a new user message object
      const newMessage: Message = {
        id: generateUUID(),
        content: userQuestionContent,
        role: "user",
      };
      
      // Add to history sidebar if it's the first message of a new chat
      // This logic might be redundant if appendAndTrigger also handles it, review if needed
      if (messagesRef.current.length === 0 && !addedToHistoryRef.current) {
        addedToHistoryRef.current = true;
        addChat({
          title: userQuestionContent.substring(0, 30) + (userQuestionContent.length > 30 ? "..." : ""),
          preview: userQuestionContent.substring(0, 100),
        });
      }
      
      // Append new user message to UI immediately
      await append(newMessage); 
      // messagesRef.current now contains this newly appended user message.
      setInputContent(""); // Clear the input field

      // Prepare history for the API call
      // History should be all messages *before* the newMessage we just added
      const historyForAPI: HistoryItem[] = messagesRef.current
        .filter(msg => msg.id !== newMessage.id) // Exclude the current user's new message
        .map(msg => ({
          role: msg.role === 'user' ? 'user' : 'assistant', // Adjust 'assistant' to 'model' for Gemini
          content: msg.content,
        }));

      // Call your LLM streaming function
      await streamChat({ // Ensure streamChat is adapted for Gemini
        inputContent: userQuestionContent, // The actual question just submitted
        history: historyForAPI,            // The conversation leading up to this question
        setIsLoading,
        append
      });
    },
    [inputContent, setInputContent, setIsLoading, append, addChat /* messagesRef is indirectly used */]
  );
  
  // Wrapper for form's onSubmit prop
  const onSubmit = (e: React.FormEvent<HTMLFormElement>) => {
    handleSubmit(e);
  };

  // Function to handle changes in the input field
  const handleInputChange = (
    e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>
  ) => {
    setInputContent(e.target.value);
  };

  return (
    <div className="flex flex-col w-full max-w-3xl pt-14 pb-60 mx-auto stretch">
      {/* Component to display chat messages */}
      <ChatMessage isLoading={isLoading} messages={swrMessages || []} /> {/* Ensure swrMessages is not undefined */}

      {/* Chat input component */}
      <ChatInput
        chatId={id}
        userInput={inputContent}
        handleInputChange={handleInputChange} // Pass the defined function
        handleSubmit={onSubmit}               // Pass the submission handler
        isLoading={isLoading}
        messages={swrMessages || []}          // Pass SWR messages for UI logic in ChatInput if needed
        appendAndTrigger={appendAndTrigger}   // Pass handler for suggested actions
      />
    </div>
  );
}