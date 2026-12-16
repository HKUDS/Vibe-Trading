"""OKX account, market and order connector using the optional python-okx SDK.

The selected profile sets the simulated-trading header. Public market reads
cannot confirm the environment of a private account. Connection checks require
a matching UID when expected_uid is set. Live orders require the mandate gate.
"""
