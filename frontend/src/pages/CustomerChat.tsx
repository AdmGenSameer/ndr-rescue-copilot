import { useParams } from "react-router-dom";
import { ChatLauncher } from "../components/ChatLauncher";
import { CustomerThread } from "../components/CustomerThread";

/** `/chat` starts or finds a demo chat; `/chat/:conversationId` is the page a customer sees. */
export function CustomerChat() {
  const { conversationId } = useParams<{ conversationId?: string }>();
  return conversationId ? (
    <CustomerThread key={conversationId} conversationId={conversationId} />
  ) : (
    <ChatLauncher />
  );
}
