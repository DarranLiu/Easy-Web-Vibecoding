"""Isolated OpenSSH interoperability fixture. Temporary keys and files stay in the test directory."""
import asyncio
import json
from pathlib import Path
import subprocess
import shlex
import re
import sys

import asyncssh


async def main():
    root = Path(sys.argv[1])
    files = root / "remote"
    files.mkdir()
    (files / "ssh-note.txt").write_text("SFTP round trip", encoding="utf-8")
    client = root / "identity"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(client)], check=True)
    allowed = asyncssh.read_public_key(str(client) + ".pub")
    host = asyncssh.generate_private_key("ssh-ed25519")

    class Server(asyncssh.SSHServer):
        def begin_auth(self, username):
            return True

        def public_key_auth_supported(self):
            return True

        def validate_public_key(self, username, key):
            return username == "tester" and key == allowed

    async def shell(process):
        if (process.command or "").startswith("bash -c "):
            cmd = shlex.split(process.command)
            assert cmd[0:2] == ["bash", "-c"] and "sudo -v" in cmd[2]
            assert cmd[-4] == "127.0.0.1" and cmd[-3] in ("19443","18000")
            nonce = cmd[-2]
            assert re.fullmatch("[0-9a-f]{32}", nonce)
            if cmd[-3] == "19443":
                process.stdout.write("Existing Easy backend on source port 9443\nEV_ELSEWHERE_"+nonce+"\n")
                process.exit(0)
                return
            process.stdout.write("EV_MISSING_"+nonce+"\n")
            if (await process.stdin.readline()).strip() != "INSTALL":
                process.exit(0)
                return
            process.stdout.write("fixture sudo approval required\n")
            if (await process.stdin.readline()).strip() != "approve":
                process.exit(1)
                return
            process.channel.set_echo(False)
            process.stdout.write("EV_TOKEN_"+nonce+"\n")
            token = (await process.stdin.readline()).strip()
            assert re.fullmatch("[0-9a-f]{64}", token)
            (root / "new-service-token").write_text(token)
            process.stdout.write("EV_INSTALLED_"+nonce+"\n")
            process.exit(0)
            return
        if process.command:
            process.stdout.write(json.dumps({"host":"ssh-fixture","os":"Linux","cores":2,"time":1,"cpu":3,
                "memory_total":4096,"memory_available":2048,"disk_total":4096,"disk_used":1024,"gpu":{"hosts":[]}}))
            process.exit(0)
            return
        process.stdout.write("OpenSSH integration ready\r\n")
        async for line in process.stdin:
            process.stdout.write("remote received " + line)
        process.exit(0)

    listener = await asyncssh.listen("127.0.0.1", 0, server_factory=Server, server_host_keys=[host],
        process_factory=shell, sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(files)))
    port = listener.get_port()
    trust = root / "known_hosts"
    trust.write_bytes(("[127.0.0.1]:"+str(port)+" ").encode() + host.export_public_key())
    print(json.dumps({"port":port,"identity":str(client),"trust":str(trust)}), flush=True)
    await listener.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
