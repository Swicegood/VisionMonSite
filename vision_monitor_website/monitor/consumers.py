import json
import logging
from channels.generic.websocket import AsyncWebsocketConsumer

logger = logging.getLogger(__name__)

class LLMOutputConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        await self.channel_layer.group_add("llm_output", self.channel_name)
        await self.accept()
        logger.info("WebSocket connection established")

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard("llm_output", self.channel_name)
        logger.info(f"WebSocket disconnected with code {close_code}")

    async def receive(self, text_data):
        text_data_json = json.loads(text_data)
        message_type = text_data_json.get('type', 'default')
        message = text_data_json.get('message', '')
        
        logger.debug(f"Received message of type '{message_type}' from WebSocket: {message}")
        
        # Broadcast message to all connected clients
        await self.channel_layer.group_send(
            "llm_output",
            {
                "type": "send_message",
                "message_type": message_type,
                "message": message
            }
        )

    async def send_message(self, event):
        message_type = event.get('message_type', 'default')
        message = event['message']

        # Structure the outgoing message
        outgoing_message = {
            'type': message_type,
            'message': message
        }

        await self.send(text_data=json.dumps(outgoing_message))
        logger.debug(f"Sent message of type '{message_type}' to WebSocket: {message}")

class MonitorAlertConsumer(LLMOutputConsumer):
    """Receive only typed alerts, without forwarding the caption stream."""

    async def receive(self, text_data=None, bytes_data=None):
        return

    async def send_message(self, event):
        from .config import camera_names, camera_indexes
        try:
            data = json.loads(event["message"])
            if data.get("type") != "alert":
                return
            status = {"ALERT": "alert", "RESOLVED": "resolved", "FLAPPING_START": "flapping",
                      "FLAPPING_END": "stable"}[data["alert_type"]]
            for key, name in camera_names.items():
                index = camera_indexes[key]
                if data["camera_id"] in (key, name, f"{name} {index}"):
                    await self.send(text_data=json.dumps({"index": index, "status": status}))
                    return
        except (ValueError, AttributeError, KeyError, TypeError):
            return
