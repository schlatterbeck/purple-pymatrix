"""Attachments: downloaded once to the account's media directory and linked to the messages."""
import asyncio
import base64
import urllib.parse

import nio

from purple_matrix.matrix_backend.media import MediaFiles
from purple_matrix.matrix_backend.sync import StateStore, SyncLoop
from test_sync_synapse import scenario

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
NOTES = b"an attachment, not an image\n"


async def upload(client, data, content_type, filename, encrypt=False):
    import io

    resp, info = await client.upload(io.BytesIO(data), content_type, filename, filesize=len(data), encrypt=encrypt)
    assert isinstance(resp, nio.UploadResponse), resp
    return resp.content_uri, info


@scenario
async def test_attachments_are_downloaded_to_the_account_directory(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Media")
    media = MediaFiles(tmp_path / "media", me.client)
    me.loop = SyncLoop(me.client, me.creds.user_id, me.creds.device_id, StateStore(tmp_path / "state"),
                       me.collector.deliver, media=media)
    me.task = me.collector.task = asyncio.create_task(me.loop.run())
    await me.synced()

    picture, _ = await upload(peer.client, PNG, "image/png", "a picture.png")
    # The *upload* name is harmless (aiohttp warns about something like "../../etc passwd.txt" in a
    # Content-Disposition); the message carries the odd name, which is what has to be sanitised.
    notes, _ = await upload(peer.client, NOTES, "text/plain", "passwd.txt")
    await peer.client.room_send(room, "m.room.message", {
        "msgtype": "m.image", "body": "a picture.png", "filename": "a picture.png", "url": picture,
        "info": {"w": 1, "h": 1, "size": len(PNG), "mimetype": "image/png"}})
    await peer.client.room_send(room, "m.room.message", {
        "msgtype": "m.file", "body": "../../etc passwd.txt", "filename": "../../etc passwd.txt", "url": notes,
        "info": {"size": len(NOTES), "mimetype": "text/plain"}})
    await me.collector.wait(lambda: len(me.collector.lines()) >= 2, "the two messages")

    image_line, file_line = me.collector.lines()
    assert image_line.attachment is not None and image_line.attachment.is_image
    assert image_line.attachment.name == "a picture.png"
    image_file = open(image_line.attachment.path, "rb").read()
    assert image_file == PNG
    assert image_line.attachment.path.startswith(str(tmp_path))

    assert file_line.attachment is not None and not file_line.attachment.is_image
    assert file_line.attachment.name == "etc passwd.txt"  # no directory part, no surprise paths
    assert open(file_line.attachment.path, "rb").read() == NOTES

    # Once downloaded, a file is not downloaded again (a restarted client finds it on disk).
    assert await media.fetch(picture, "a picture.png") == image_line.attachment.path
    again = MediaFiles(tmp_path / "media", me.client)
    assert await again.fetch(picture, "a picture.png") == image_line.attachment.path


@scenario
async def test_an_attachment_that_cannot_be_downloaded_leaves_the_mxc_link(user, tmp_path):
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Broken")
    media = MediaFiles(tmp_path / "media", me.client)
    me.loop = SyncLoop(me.client, me.creds.user_id, me.creds.device_id, StateStore(tmp_path / "state"),
                       me.collector.deliver, media=media)
    me.task = me.collector.task = asyncio.create_task(me.loop.run())
    await me.synced()
    await peer.client.room_send(room, "m.room.message", {
        "msgtype": "m.image", "body": "gone.png", "filename": "gone.png",
        "url": "mxc://localhost/doesnotexist", "info": {"mimetype": "image/png"}})
    await me.collector.wait(lambda: me.collector.lines(), "the message")
    (line,) = me.collector.lines()
    assert line.attachment is None and "mxc://localhost/doesnotexist" in line.html
    assert not list((tmp_path / "media").glob("*")) if (tmp_path / "media").exists() else True


@scenario
async def test_an_encrypted_attachment_is_decrypted_into_the_media_directory(user, tmp_path):
    """Element X and the mobile clients upload pictures AES-CTR encrypted (content.file): decrypt them."""
    me, peer = await user("me"), await user("peer")
    room = await peer.make_room_with(me, name="Secret media")
    media = MediaFiles(tmp_path / "media", me.client)
    me.loop = SyncLoop(me.client, me.creds.user_id, me.creds.device_id, StateStore(tmp_path / "state"),
                       me.collector.deliver, media=media)
    me.task = me.collector.task = asyncio.create_task(me.loop.run())
    await me.synced()

    uri, encryption = await upload(peer.client, PNG, "image/png", "secret.png", encrypt=True)
    await peer.client.room_send(room, "m.room.message", {
        "msgtype": "m.image", "body": "secret.png", "filename": "secret.png",
        "file": {**encryption, "url": uri}, "info": {"mimetype": "image/png", "size": len(PNG)}})
    await me.collector.wait(lambda: me.collector.lines(), "the message")

    (line,) = me.collector.lines()
    assert line.attachment is not None and line.attachment.is_image
    assert line.attachment.name == "secret.png"
    assert open(line.attachment.path, "rb").read() == PNG  # decrypted and intact
