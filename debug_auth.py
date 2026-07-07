import asyncio
import json
from pathlib import Path

from ctrader_openapi.client.transport import make_transport
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.client.messages import ProtoOAApplicationAuthRes, ProtoMessage
from ctrader_open_api.protobuf import Protobuf

tokens = json.loads(Path("tokens.json").read_text())
acc = tokens["accounts"]["46659639"]
access_token = acc["access_token"]

env = {}
for line in Path(".env").read_text().splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        env[k] = v
client_id = env.get("CTRADER_CLIENT_ID", "")
client_secret = env.get("CTRADER_CLIENT_SECRET", "")


async def on_frame(raw):
    proto_msg = ProtoMessage()
    proto_msg.ParseFromString(raw)
    print(f"RAW    payloadType={proto_msg.payloadType} clientMsgId={proto_msg.clientMsgId!r}")
    domain_obj = Protobuf.extract(proto_msg)
    print(f"       -> {type(domain_obj).__name__}")
    if isinstance(domain_obj, ProtoOAApplicationAuthRes):
        print(f"       -> accessToken={domain_obj.accessToken[:20]}...")


class PrintProto(CTraderProtocolClient):
    async def on_frame(self, raw):
        proto_msg = ProtoMessage()
        proto_msg.ParseFromString(raw)
        print(f"PROTO  payloadType={proto_msg.payloadType} clientMsgId={proto_msg.clientMsgId!r}")
        await super().on_frame(raw)
        print(f"       pending after handler: {list(self._pending.keys())}")


async def main():
    transport = make_transport("tcp", False, on_frame, lambda: None)
    proto = PrintProto(transport, client_id, client_secret)
    try:
        await asyncio.wait_for(transport.connect(), timeout=10)
        await proto.start()
        print("Sending app auth...")
        from ctrader_openapi.client.messages import ProtoOAApplicationAuthReq
        req = ProtoOAApplicationAuthReq()
        req.clientId = client_id
        req.clientSecret = client_secret
        fut = await proto.send(req)
        print(f"Future created, pending keys: {list(proto._pending.keys())}")
        try:
            result = await asyncio.wait_for(fut, timeout=5)
            print(f"Got result: {type(result).__name__}")
        except asyncio.TimeoutError:
            print("Timeout waiting for response")
        except Exception as e:
            print(f"Future error: {type(e).__name__}: {e}")
        await asyncio.sleep(1)
        print(f"Pending after 5s: {list(proto._pending.keys())}")
    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
    finally:
        await proto.stop()
        await transport.close()


if __name__ == "__main__":
    asyncio.run(main())
