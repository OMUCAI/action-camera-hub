"""Open GoPro SDK adapters for COHN and BLE over an OS-managed LAN."""
from copy import copy
from functools import cache


class ExternalNetwork:
    def __init__(self, interface=None, password=None):
        self.interface = interface or "external-network"

    def available_interfaces(self):
        return []

    async def connect(self, ssid, password, timeout=15):
        raise RuntimeError("Camera AP mode is disabled; use the provisioned LAN")

    async def disconnect(self):
        # Do not touch the host's Ethernet or Wi-Fi settings.
        return True

    def current(self):
        from open_gopro.network.wifi.controller import SsidState
        # No direct association with a camera hotspot. COHN has its own state.
        return None, SsidState.DISCONNECTED

    def power(self, power):
        raise RuntimeError("Host network is externally managed")

    @property
    def is_on(self):
        return False


@cache
def _cohn_client_type():
    from open_gopro import WirelessGoPro

    class CohnGoPro(WirelessGoPro):
        def _handle_cohn(self, message):
            # The SDK constructs one HttpMessage per command decorator. Its COHN
            # hook mutates the headers and certificate before sending the request.
            request = copy(message)
            request._headers = message._headers.copy()
            return super()._handle_cohn(request)

    return CohnGoPro


def camera_client(target, db, *, provision=False):
    from open_gopro import WirelessGoPro
    if provision:
        return WirelessGoPro(target=target, cohn_db=db, interfaces={WirelessGoPro.Interface.BLE},
                             wifi_adapter=ExternalNetwork)
    return _cohn_client_type()(target=target, cohn_db=db, interfaces={WirelessGoPro.Interface.COHN},
                               wifi_adapter=ExternalNetwork, maintain_state=False)
