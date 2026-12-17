import asyncio
import logging

import aiomqtt
from typing import Union

from tplinkrouter.mqtt import TpLinkRouterToMQTTCommunicator
from tplinkrouter.telnet import TelnetCommunicator
from tplinkrouter.settings import Settings


def parse_log(log_level: Union[str, int]) -> int:
    if isinstance(log_level, int) and not isinstance(log_level, bool):
        return log_level
    if isinstance(log_level, str):
        level = getattr(logging, log_level, None)
        if isinstance(level, int):
            return level
    raise ValueError(f'{log_level} is not a valid log level')


async def run_communicators(mqtt_communicator, telnet_communicator):
    tasks = [
        task for task in (
            asyncio.create_task(mqtt_communicator.publish_state()),
            asyncio.create_task(mqtt_communicator.listen_to_command()),
            telnet_communicator.listen_task,
            telnet_communicator.update_task,
        ) if task is not None
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def launch():
    settings = Settings()
    logging.basicConfig()
    logging.getLogger().setLevel(parse_log(settings.log_level))
    logging.info('Connecting to mqtt broker %s', settings.mqtt.host)
    telnet_communicator = TelnetCommunicator(
        username=settings.tplink.username,
        password=settings.tplink.password,
        host=settings.tplink.host,
        port=settings.tplink.port
    )
    client = aiomqtt.Client(
                hostname=settings.mqtt.host,
                port=settings.mqtt.port,
                username=settings.mqtt.username,
                password=settings.mqtt.password
        )
    mqtt_communicator = TpLinkRouterToMQTTCommunicator(
        client=client,
        telnet_communicator=telnet_communicator
    )
    while True:
        try:
            logging.info("launching MQTT listening and publishing task")
            async with mqtt_communicator:
                await run_communicators(mqtt_communicator, telnet_communicator)
            logging.info("MQTT listening and publishing task terminated")
        except Exception:
            logging.warning(
                "Connection to telnet or mqtt server lost; Reconnecting in %i seconds ...",
                settings.delay_before_reconnection,
                exc_info=True,
            )
            await asyncio.sleep(settings.delay_before_reconnection)


if __name__ == '__main__':
    asyncio.run(launch())
