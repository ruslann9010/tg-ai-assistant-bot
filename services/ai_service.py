import os
import io
from dotenv import load_dotenv
from gigachat import GigaChat
from gigachat.models import Chat, Messages
from typing import Optional


load_dotenv()

class AIService:
    """Class responsible for interacting with the AI API (e.g., OpenAI,
    GigaChat, or Ollama).
    """  

    def __init__(self) -> None:
        credentials = os.getenv("GIGACHAT_CREDENTIALS") 
        if not credentials:
            raise ValueError("Переменная окружения GIGACHAT_CREDENTIALS не задана или пуста!")
        self.client = GigaChat(
            credentials=credentials,
            model="GigaChat-3-Ultra",  
            verify_ssl_certs=False,
            scope="GIGACHAT_API_PERS"
        )   

    async def check_auth(self):
        await self.client.aget_models()


    async def get_response(self, messages: list, file_id: Optional[str] = None) -> str:
        """Send conversation history to GigaChat and return the AI text response.

        Builds a list of Messages objects from the provided chat history.
        If a file identifier (file_id) is provided, attaches it to the last
        user message for multimodal image analysis.

        :param messages: List of message dictionaries containing 'role' and 'content' keys.
        :param file_id: Optional identifier of an uploaded file in GigaChat storage.
        :return: Generated text response from the GigaChat model.
        """

        formatted_messages = []
        for i,  msg in enumerate(messages):
            if file_id and i == len(messages) -1: 
                formatted_messages.append(
                    Messages(role=msg['role'], content=msg['content'], attachments=[str(file_id)])
                )
            else:
                formatted_messages.append(
                    Messages(role=msg['role'], content=msg['content']))
        payload = Chat(
            messages=formatted_messages,
            model="GigaChat-3-Ultra" 
        )
        response = await self.client.achat(payload)
        return response.choices[0].message.content



    async def upload_image_photo(self, image_photo: bytes) -> str:  
        """Upload raw image bytes to GigaChat file storage.

        Wraps the provided bytes in an in-memory binary stream (io.BytesIO),
        assigns a '.jpg' filename attribute, and uploads it to the GigaChat API
        with the 'general' purpose.

        :param image_photo: Raw image content as bytes.
        :return: Unique identifier (UUID) of the uploaded file in GigaChat storage.
        """

        file_img = io.BytesIO(image_photo)
        file_img.name ='image.jpg'
        file = await self.client.aupload_file(file_img, purpose="general")  
        return file.id_