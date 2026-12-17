import asyncio
import json
import logging
from asyncio import QueueEmpty, QueueFull, Task
from dataclasses import dataclass, field
from typing import Dict, Optional

import telnetlib3

from telnetlib3 import TelnetReader, TelnetWriter

from .tplink_config import REFRESH_CMD, frame_to_dict, GET_SERIAL_CMD, serial_pattern


STATE_QUEUE_MAXSIZE = 1
COMMAND_QUEUE_MAXSIZE = 10


@dataclass
class TelnetCommunicator:

    username: str
    password: str
    host: str
    port: int
    state_message_queue: asyncio.Queue[Dict[str, str]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=STATE_QUEUE_MAXSIZE)
    )
    command_messsage_queue: asyncio.Queue[str] = field(
        default_factory=lambda: asyncio.Queue(maxsize=COMMAND_QUEUE_MAXSIZE)
    )
    reader: Optional[TelnetReader] = None
    writer: Optional[TelnetWriter] = None
    serial: Optional[str] = None
    listen_task: Optional[Task] = None
    update_task: Optional[Task] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def listen_command(self):
        if self.command_messsage_queue is not None:
            while True:
                cmd = await self.command_messsage_queue.get()
                if isinstance(cmd, bytes):
                    cmd = cmd.decode()
                logging.debug("writing command: %s", cmd)
                await self.execute_command(cmd)

    async def execute_command(self, cmd: str) -> str:
        async with self.lock:
            logging.debug("execute command: %s", cmd)
            self.writer.write(f'{cmd}\n')
            outp = ''
            while 'cmd:SUCC' not in outp:
                chunk = await self.reader.read(1024)
                if not chunk:
                    raise ConnectionError("Connection to telnet server lost")
                outp += chunk
                if 'cmd:SUCC' not in outp:
                    logging.debug("receive unknown msg: %s", chunk)
            return outp

    async def _cancel_background_tasks(self):
        tasks = [task for task in (self.listen_task, self.update_task) if task is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logging.debug("background task terminated with an error", exc_info=True)
        self.listen_task = None
        self.update_task = None

    async def update(self):
        while True:
            outp = await self.execute_command(REFRESH_CMD)
            frame = frame_to_dict(outp)
            if frame:
                try:
                    logging.debug(f"wifi_frame: {json.dumps(frame)}")
                    try:
                        self.state_message_queue.put_nowait(frame)
                    except QueueFull:
                        # Keep the most recent state instead of dropping it.
                        try:
                            self.state_message_queue.get_nowait()
                        except QueueEmpty:
                            pass
                        self.state_message_queue.put_nowait(frame)
                except TypeError:
                    logging.debug("malformed frame: %s", frame)
            else:
                logging.debug("receive unknown message: %s", outp)
            logging.debug('waiting for 10 seconds...')
            await asyncio.sleep(10)

    async def get_serial(self) -> str:
        outp = await self.execute_command(GET_SERIAL_CMD)
        logging.debug("received message: %s", outp)
        result = serial_pattern.search(outp)
        return result.group(1)

    async def authenticate(self):
        while True:
            # read stream until '?' mark is found
            outp = await self.reader.read(1024)
            if not outp:
                raise ConnectionError("Connection to telnet server closed during authentication")
            elif 'username:' in outp:
                # reply all questions with 'y'.
                self.writer.write(f'{self.username}\n')
            elif 'password:' in outp:
                self.writer.write(f'{self.password}\n')
            elif 'Welcome' in outp:
                break
            else:
                logging.debug("receive unknown message: %s", outp)

    async def __aenter__(self):
        await self._cancel_background_tasks()

        self.reader, self.writer = await telnetlib3.open_connection(self.host, self.port)

        logging.info("connected to telnet server %s", self.host)
        await self.authenticate()
        logging.info("authenticated to telnet server %s", self.host)
        self.serial = await self.get_serial()
        logging.info("device serial: %s" ,self.serial)
        self.listen_task = asyncio.create_task(self.listen_command())
        self.update_task = asyncio.create_task(self.update())
        logging.info("telnet communicator launched")
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self._cancel_background_tasks()
        self.writer.write('logout\n')
        await self.writer.protocol.waiter_closed
        logging.info("telnet communicator closed")
