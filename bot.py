#!/usr/bin/python3

import os
from lib.config import *

# Webhook mode (a listening web server) is needed for serverless platforms, Slack,
# or self-hosted with telegramOutgoingWebhook set. Otherwise self-hosted uses
# Telegram long polling, which needs no web server and no extra modules.
webhook_mode = bool(config_telegramOutgoingWebhook or config_slackOutgoingWebhook)
if os.environ.get("AWS_LAMBDA_FUNCTION_NAME") is None and 'GCF_BLOCK_RUNTIME' not in os.environ:
	if webhook_mode:
		print("We are running self-hosted (webhook mode)!")
		import gevent.monkey
		gevent.monkey.patch_all()
		from gevent import pywsgi
	else:
		print("We are running self-hosted (Telegram long polling)!")
elif 'CNB_STACK_ID' in os.environ and 'google' in os.environ.get("CNB_STACK_ID"):
	print("We are running as a Google Cloud Function!")
else:
	print("We are running as a Lambda Function!")

import json
import re
import time
from sys import stderr
from urllib.parse import urlparse

import lib.worker as worker
import lib.palette as palette
import lib.openrouter as openrouter
import lib.store as store
import lib.deadline as deadline
store.check()
from lib.styles import STYLES, RETIRED_CUES
if config_telegramBotToken:
	import lib.telegram as telegram
	botName = telegram.botName

import threading
#import multiprocessing

def lambda_handler(event, context):
	deadline.start(context) # so slow waits give up before Lambda kills us
	response = main(event)
	if response:
		return response
	else:
		return ''

def google_function_handler(request):
	import functions_framework
	import json
	response = hello_http(request)
	@functions_framework.http
	def hello_http(request):
		headers = {}
		for k, v in sorted(request.headers.items()):
			headers[k] = v
		uri = request.path
		body = request.get_json(silent=True)
		args = request.args
		event = { 'headers': headers, 'uri': uri, 'body': body, 'args': args}
		response = main(event)
	if response:
		return response
	else:
		return ''

def wsgi_handler(environ, start_response):
	headers = {}
	for h in sorted(environ.items()):
		if not h[0].startswith('wsgi.'):
			if h[0].startswith('HTTP_'):
				header = h[0].lstrip('HTTP_').replace('_', '-').title()
				headers[header] = h[1]
			else:
				headers[h[0]] = h[1]
	uri = environ['PATH_INFO']
	if 'CONTENT_TYPE' in environ and environ['CONTENT_TYPE'] == 'application/json':
		body = json.loads(environ['wsgi.input'].read())
	else:
		for item in event['headers'].getitems():
			print(item, file=stderr)
		print("ignoring non-json request", file=stderr)
		return b['']

	event = { 'headers': headers, 'uri': uri, 'body': body }
	status = '200 OK'
	headers = [('Content-type', 'application/json')]
	start_response(status, headers)
	response = main(event)
	if response:
		response = bytes(response, "utf-8")
		return [response]
	else:
		return [b'']

def startWorker(service, chat_id, user, message, botName, userRealName, chat_type, message_id, file_id, style=None, edit_message_id=None, button=None):
	def runWorker():
		worker.process_request(service, chat_id, user, message, botName, userRealName, chat_type, message_id, file_id, style, edit_message_id, button)

	# process in a background thread so we don't keep the requesting client waiting
	t = threading.Thread(target=runWorker)
	t.start()
	return t

def money(amount):
	return f'${amount:,.4f}' if amount < 1 else f'${amount:,.2f}'

def replyCredits(chat_id, user_id, message_id):
	"""/credits (also /tokens, /usage, /cost): what OpenRouter says the bot has spent today, this week and this month.
	If TELEGRAM_ALLOWED_USER_IDS lists user ids, only those users may ask. With "all", or no list, anyone who can talk to the bot can."""
	if not config_telegramAllowAll and config_telegramAllowedUserIDs and user_id not in config_telegramAllowedUserIDs:
		print(user_id, "is not allowed to see spend. Ignoring.", file=stderr)
		telegram.sendMessage(chat_id, "Sorry, only approved users can see usage.", message_id)
		return
	ok, spent = openrouter.spend()
	if not ok:
		telegram.sendMessage(chat_id, "Couldn't get usage from OpenRouter: " + spent, message_id)
		return
	telegram.sendMessage(chat_id, "OpenRouter spend\ntoday: " + money(spent['today']) + "\nweek: " + money(spent['week']) + "\nmonth: " + money(spent['month']), message_id)

def imageFileId(msg):
	"""The Telegram file_id of the picture in a message (largest size of a photo, or an image sent as a file), if any."""
	if msg.get("photo"):
		return msg["photo"][-1]["file_id"]
	document = msg.get("document") or {}
	if document.get("mime_type", "").startswith("image/"):
		return document["file_id"]

def forwardedFromThisBot(msg):
	"""When this bot first sent the message that msg is a forward of (epoch seconds), or None if msg is not
	a forward of one of this bot's own messages."""
	origin = msg.get("forward_origin") or {}
	sender = origin.get("sender_user") if origin.get("type") == "user" else msg.get("forward_from") # forward_from: Bot API before 7.0
	me = telegram.botName # not the global botName, which a Slack event replaces
	if not sender or not sender.get("is_bot") or not me or '@' + sender.get("username", "").lower() != me.lower():
		return None
	return origin.get("date") or msg.get("forward_date")

def importForwarded(msg, chat_id, message_id):
	"""One of this bot's own pictures, forwarded to it in a private chat, is added to the image history so that
	pictures made before the history existed can be recorded. Nothing is generated. Returns True if msg was one.
	The record is named after the file, so forwarding the same picture twice does not add it twice."""
	created = forwardedFromThisBot(msg)
	if not created or not msg.get("photo"):
		return False
	photo = msg["photo"][-1] # the largest size
	print("[Telegram forward of our own picture]: adding it to the image history")
	caption, command = worker.split_model_tag(msg.get("caption", "")) # the model's hashtag says which model made it
	if store.import_image(chat_id, 'f' + photo["file_unique_id"], caption, command or config_telegramBotCommand, photo["file_id"], int(created)):
		if not telegram.setMessageReaction(chat_id, message_id, "👍"): # reactions can be refused; say so in words instead
			telegram.sendMessage(chat_id, "Saved to the image history.", message_id)
	else:
		telegram.sendMessage(chat_id, "Sorry, that picture could not be saved to the image history.", message_id)
	return True

# Telegram delivers an album as one message per picture, and only one of them carries the caption. When that
# caption has #storeonly, #upscale or #strict, it is noted so the album's other pictures get the same treatment. They
# may reach us before the captioned one has been handled (each webhook call runs on its own), so they wait a
# little for the note. With long polling messages are handled one after another, so there is nothing to wait for.
ALBUM_WAIT = 5 # seconds
polling = False

def withAlbumCaption(msg, chat_id):
	"""msg, with the album's tagged caption filled in if msg is a picture in such an album and has no caption itself."""
	album = msg.get("media_group_id")
	if not album or not imageFileId(msg):
		return msg
	caption = msg.get("caption") or ""
	tagged = lambda text: STORE_ONLY.search(text) or any(wants(text, botName) for wants in (worker.wants_upscale, worker.wants_strict, worker.wants_palette))
	if caption:
		# noted whether it is tagged or not, so the album's other pictures stop waiting as soon as it has been seen
		store.remember_album(chat_id, album, caption)
		return msg
	waited = 0
	while True:
		inherited = store.album_caption(chat_id, album)
		if inherited is not None or polling or waited >= ALBUM_WAIT:
			break
		time.sleep(1)
		waited += 1
	if not inherited or not tagged(inherited):
		return msg
	print("[Telegram album]: using the caption of another picture in the album")
	return dict(msg, caption=inherited)

STORE_ONLY = re.compile(r'(?<!\w)#storeonly(?!\w)', re.IGNORECASE)

MAX_STORED_FILE = 20 * 1024 * 1024 # Telegram lets a bot (and so a gallery) download files up to 20 MB

def storeOnly(msg, chat_id, message_id, edited=False):
	"""A picture posted with #storeonly in its caption, or a picture that someone replies to with #storeonly, is added
	to the image history as it is, so that a gallery can show it. Nothing is generated. Returns True if msg was such a
	post or reply (also when the picture could not be saved). An edit does nothing: otherwise editing the caption
	would put back a picture that was deleted."""
	text = msg.get("caption") or msg.get("text") or ""
	if not STORE_ONLY.search(text):
		return False
	picture = msg # the message that holds the picture: this one, or the one it replies to
	if not (msg.get("photo") or msg.get("document")):
		picture = msg.get("reply_to_message") or {}
		if not (picture.get("photo") or picture.get("document")):
			return False # the tag in ordinary text
	if edited:
		return True
	document = picture.get("document") or {}
	if picture.get("photo"):
		file_id = picture["photo"][-1]["file_id"] # the largest size
	elif document.get("mime_type") == "image/jpeg":
		if not 0 < document.get("file_size", 0) <= MAX_STORED_FILE:
			telegram.sendMessage(chat_id, "That file is too large to save: #storeonly takes files up to 20 MB.", message_id)
			return True
		file_id = document["file_id"]
	else:
		telegram.sendMessage(chat_id, "#storeonly needs a photo, or a JPEG sent as a file.", message_id)
		return True
	# the tag and the bot's name are not part of the caption
	tidy = lambda words: worker.without_mention(STORE_ONLY.sub(' ', words), botName)
	caption = tidy(text)
	record_id = str(picture["message_id"])
	if picture is not msg:
		if (store.get(chat_id, record_id) or {}).get('images'): # saving would replace it, and with it every style made for it
			telegram.sendMessage(chat_id, "That picture is already in the image history.", message_id)
			return True
		caption = caption or tidy(worker.split_model_tag(picture.get("caption"))[0]) # what the reply says, else the picture's own caption
	print("[Telegram #storeonly]: adding the picture to the image history")
	if store.import_image(chat_id, record_id, caption, STORE_ONLY_COMMAND, file_id, int(picture.get("date") or time.time())):
		if not telegram.setMessageReaction(chat_id, message_id, "👍"): # reactions can be refused; say so in words instead
			telegram.sendMessage(chat_id, "Saved to the image history.", message_id)
	else:
		telegram.sendMessage(chat_id, "Sorry, that picture could not be saved to the image history.", message_id)
	return True

DELETE = re.compile(r'(?<!\w)#delete(?!\w)', re.IGNORECASE)

def mayDelete(chat_id, user_id, chat_type):
	"""Deleting is for the users listed by id in TELEGRAM_ALLOWED_USER_IDS ("all" does not count) and,
	in a group, for that group's owner and administrators."""
	return user_id in config_telegramAllowedUserIDs or (chat_type != "private" and telegram.isChatAdmin(chat_id, user_id))

def deletePicture(msg, chat_id, user_id, chat_type, message_id):
	"""A reply of #delete to a picture removes that picture's record from the image history, with every style made
	for it, so a gallery no longer shows it. The messages in the chat are left alone. Returns True if msg was such a reply."""
	text = msg.get("text") or msg.get("caption") or ""
	slash = worker.is_command(text, DELETE_COMMAND, botName) # /delete, which needs no @botname in a group
	if not slash and not DELETE.search(text):
		return False
	target = msg.get("reply_to_message")
	if not target or not imageFileId(target):
		if slash:
			telegram.sendMessage(chat_id, "To delete a picture from the image history, reply to it with /delete.", message_id)
		return slash
	if not mayDelete(chat_id, user_id, chat_type):
		print(user_id, "is not allowed to delete pictures. Ignoring.", file=stderr)
		telegram.sendMessage(chat_id, "Sorry, only the bot's approved users and this group's admins can delete pictures.", message_id)
		return True
	# a picture is recorded under its message, or under its file when it was added by forwarding it to the bot
	record_ids = [str(target["message_id"])]
	if target.get("photo"):
		record_ids.append('f' + target["photo"][-1]["file_unique_id"])
	total = 0
	for record_id in record_ids:
		count = store.forget(chat_id, record_id)
		if count is None:
			telegram.sendMessage(chat_id, "Sorry, that picture could not be deleted from the image history.", message_id)
			return True
		total += count
	sender = target.get("from") or {}
	if botName and sender.get("is_bot") and '@' + sender.get("username", "").lower() == telegram.botName.lower():
		# one of our own pictures: take its buttons away, or the next press would make and record a new image
		telegram.editButtons(chat_id, target["message_id"], {'inline_keyboard': []})
	if total:
		print("[Telegram #delete]: removed", total, "image(s)")
		if not telegram.setMessageReaction(chat_id, message_id, "👍"): # reactions can be refused; say so in words instead
			telegram.sendMessage(chat_id, "Deleted from the image history.", message_id)
	else:
		telegram.sendMessage(chat_id, "That picture is not in the image history.", message_id)
	return True

def filedStyle(chat_id, picture):
	"""The style the picture is filed under (e.g. Rubber stamp), so a #strict or #upscale of it is filed the same way.
	Only the record changes: what is sent to the image model stays the same."""
	source = store.get(chat_id, str(picture.get("message_id"))) or {}
	if source.get("command") == PALETTE_COMMAND: # a palette's views ('vivid-8') are not styles to file a result under
		return None
	return (source.get("current") or "").replace(store.BASE, "") or None

def withReference(msg, chat_id, chat_type, message, file_id):
	"""A picture sent as a reply to another picture, with an instruction ("replace the logo on the shirt with this"):
	the picture replied to is changed as the instruction says, with the one sent as the reference, as #strict does.
	Returns (file_ids, message, filed style), or None if msg is not such a reply, and is handled as before.
	file_ids is the two file_ids, picture replied to first, separated by a space (Telegram's never contain one): it is
	kept as the result's source, so Retry sends both again. Not for an album (which picture would be the reference?),
	nor for #upscale or #palette, which work on the picture sent, as before."""
	replied = msg.get("reply_to_message") or {}
	target = imageFileId(replied)
	command, prompt, addressed = worker.parse_command(message, botName)
	if not target or msg.get("media_group_id") or not (addressed or chat_type == "private"):
		return None
	if worker.wants_upscale(message, botName) or worker.wants_palette(message, botName):
		return None
	if not worker.without_tag(worker.STRICT, prompt):
		return None # no instruction: variations of the picture sent, as before
	print("[Telegram picture reply to a picture]: changing the picture replied to, with the one sent as the reference")
	if not worker.wants_strict(message, botName):
		message += ' #strict'
	return target + ' ' + file_id, message, filedStyle(chat_id, replied)

def parseTelegram(inbound):
	"""Extract what the worker needs from a Telegram update. Returns None if it should be ignored."""
	file_id = False
	source_style = None # the style of a picture being replied to, for filing the result
	user = userRealName = ''
	if "callback_query" in inbound:
		return parseTelegramCallback(inbound["callback_query"])
	# An edited message arrives as its own kind of update. We only react to an edit that tags the bot (or is a command),
	# so fixing a typo in an ordinary message does nothing.
	edited = "message" not in inbound and "edited_message" in inbound
	if "message" not in inbound and not edited:
		return
	msg = inbound["edited_message"] if edited else inbound["message"]
	message_id = str(msg["message_id"])
	chat_id = str(msg["chat"]["id"])
	user_id = str(msg["from"]["id"])
	chat_type = msg["chat"]["type"]
	if "username" in msg["from"]:
		user = '@' + msg["from"]["username"]
		userRealName = msg["from"]["first_name"]
	else:
		user = userRealName = '@' + msg["from"]["first_name"]
	if chat_type == "private": # Anyone can find and PM the bot so we need to be careful
		if telegram_user_allowed(user_id):
			print(user, userRealName, user_id, "is whitelisted for private message")
		else:
			print(user, userRealName, user_id, "is not whitelisted. Ignoring.", file=stderr)
			return
		if not edited and importForwarded(msg, chat_id, message_id):
			return
	if not edited:
		msg = withAlbumCaption(msg, chat_id)
	if storeOnly(msg, chat_id, message_id, edited):
		return
	if deletePicture(msg, chat_id, user_id, chat_type, message_id): # for an edited reply too: deleting twice does no harm
		return
	if "text" in msg:
		message = msg["text"]
		print("[Telegram]:", user, message)
		command, prompt, addressed = worker.parse_command(message, botName)
		if edited and (not addressed or command in CREDITS_COMMANDS):
			print("[Telegram edit]: not addressed to the bot, ignoring")
			return
		if command in CREDITS_COMMANDS and (addressed or chat_type == "private"):
			replyCredits(chat_id, user_id, message_id)
			return
		# A reply to a picture works on that picture: variations, with whatever else the reply says as the note, or
		# one faithful change with #strict, or a redraw at full size with #upscale. A command chooses the model.
		# In a group the reply must tag the bot or start with a command, so that people can still talk about a
		# picture without paying for images; in a private chat every reply is for the bot.
		replied = msg.get("reply_to_message") or {}
		replied_image = imageFileId(replied)
		if replied_image and (addressed or chat_type == "private"):
			file_id = replied_image
			source_style = filedStyle(chat_id, replied)
			if worker.wants_palette(message, botName):
				message_id = str(replied.get("message_id")) # the palette replies to the picture, so its buttons can find it
			print("[Telegram reply to a picture]:", user, message)
	elif "photo" in msg:
		message = worker.split_model_tag(msg.get("caption", ''))[0] # a repost of one of our pictures: not part of the note
		file_id = msg["photo"][-1]["file_id"]
		print("[Telegram photo]:", user, message)
		if edited and not worker.parse_command(message, botName)[2]:
			print("[Telegram edit]: not addressed to the bot, ignoring")
			return
	elif "document" in msg:
		mime_type = msg["document"]["mime_type"]
		message = worker.split_model_tag(msg.get("caption", ''))[0]
		if not mime_type.startswith('image/'):
			print("[Telegram document unhandled mime_type]:", user, mime_type, message)
			return
		file_id = msg["document"]["file_id"]
		print("[Telegram document]:", user, mime_type, message)
		if edited and not worker.parse_command(message, botName)[2]:
			print("[Telegram edit]: not addressed to the bot, ignoring")
			return
	else:
		print("[telegram]: unhandled message without text/photo/document")
		return
	if file_id and "text" not in msg:
		reference = withReference(msg, chat_id, chat_type, message, file_id)
		if reference:
			file_id, message, source_style = reference
	return chat_id, user, userRealName, message, chat_type, message_id, file_id, source_style, None, None

def originalPrompt(msg):
	"""Recover the prompt a button's image was made from. The caption shows the prompt actually used
	(which may be cleaned up and styled), so prefer the user's original message that the image replies to."""
	original = msg.get("reply_to_message") or {}
	text = original.get("text") or original.get("caption")
	if text:
		command, prompt, addressed = worker.parse_command(text, botName)
		if addressed and prompt:
			return prompt
	# the original message is gone: undo what we added to the caption
	caption = worker.split_model_tag(msg.get("caption"))[0]
	caption = re.sub(r"\n\nStyle: .*$", "", caption, flags=re.S) # captions from older versions
	for cue in [cue for label, cue in STYLES.values()] + RETIRED_CUES:
		if caption.endswith(", " + cue):
			return caption[:-len(", " + cue)]
	return caption

def paletteButton(query, parts):
	"""Show a palette another way (vivid or average colours; 8 or 16 of them, or Tones), in place. The palette
	replies to the picture it was made from, which is how the picture is found again: nothing about it is saved."""
	msg = query["message"]
	if len(parts) != 3 or parts[1] == "-":
		telegram.answerCallbackQuery(query["id"], "Already showing this one")
		return
	mode, layout = parts[1], parts[2]
	if mode not in palette.MODES: # an option since removed (Blend), on an older palette: show Vivid
		mode = 'vivid'
	if layout not in telegram.PALETTE_LAYOUTS:
		return
	chat_type = msg["chat"]["type"]
	if chat_type == "private" and not telegram_user_allowed(str(query["from"]["id"])):
		telegram.answerCallbackQuery(query["id"])
		return
	picture = imageFileId(msg.get("reply_to_message") or {})
	if not picture:
		telegram.answerCallbackQuery(query["id"], "Sorry, I can't find the picture this palette was made from.", alert=True)
		return
	chat_id, message_id = str(msg["chat"]["id"]), str(msg["message_id"])
	claim = store.claim(chat_id, message_id)
	if not claim:
		telegram.answerCallbackQuery(query["id"], "Still painting, one moment\u2026")
		return
	try:
		telegram.answerCallbackQuery(query["id"])
		keyboard = telegram.paletteKeyboard(mode, layout)
		view = (store.get(chat_id, message_id) or {}).get("images", {}).get(f'{mode}-{layout}')
		if view and telegram.editPhoto(chat_id, message_id, view["file_id"], view["caption"], keyboard):
			store.set_current(chat_id, message_id, f'{mode}-{layout}') # a view made before: no need to draw it again
			return
		telegram.editButtons(chat_id, message_id, telegram.paletteKeyboard(*previousPalette(msg), pending=(mode, layout)))
		grid, caption = worker.make_palette(picture, mode, layout)
		sent = grid and telegram.editPhoto(chat_id, message_id, grid, caption, keyboard)
		if sent:
			worker.save_palette(chat_id, dict(sent, message_id=message_id), caption, mode, layout, picture)
		else:
			print("[Telegram palette]: could not redraw:", caption if not grid else "edit failed", file=stderr)
			telegram.editButtons(chat_id, message_id, telegram.paletteKeyboard(*previousPalette(msg)))
			if not grid:
				telegram.sendMessage(chat_id, caption, message_id)
	finally:
		store.release(chat_id, message_id, claim)

def previousPalette(msg):
	"""(mode, layout) a palette message showed, read from its highlighted buttons, to show a press on the right
	keyboard and to put it back if the press fails."""
	selected = [b.get("text") for row in (msg.get("reply_markup") or {}).get("inline_keyboard") or [] for b in row if b.get("callback_data") == "p:-:-"]
	mode = next((key for key, label in telegram.PALETTE_LABELS.items() if label in selected), "vivid")
	layout = next((key for key, label in telegram.PALETTE_LAYOUTS.items() if label in selected), "8")
	return mode, layout

def parseTelegramCallback(query):
	"""A press of a button under an image. callback_data is '<action>:<command>:<style>'.
	Every press replaces the image in place. 'g' goes to a style: if we already made that image it is shown
	straight away from the store (no model calls); otherwise, and for 'r' (Remix), a new one is generated.
	's' and 'u' (Retry, under a #strict or #upscale result) make it again from the same picture (and instruction)."""
	if "message" not in query:
		return
	data = query.get("data", "")
	if data == "reload": # buttons on images sent before styles existed
		data = "r:" + config_telegramBotCommand + ":"
	parts = data.split(":")
	if parts[0] == "n": # a button on an image that is still being made
		telegram.answerCallbackQuery(query["id"], "Still painting, one moment\u2026")
		return
	if parts[0] == "p": # a button under a palette
		return paletteButton(query, parts)
	if len(parts) != 3 or parts[0] not in ("g", "r", "s", "u") or parts[1] not in image_models:
		return
	action, command, style = parts
	msg = query["message"]
	if style and style not in STYLES: # a button of a style that has since been removed, on an older message
		telegram.answerCallbackQuery(query["id"], "That style is no longer offered. The buttons have been updated.")
		chat, message = str(msg["chat"]["id"]), str(msg["message_id"])
		showing = ((store.get(chat, message) or {}).get("current") or "").replace(store.BASE, "")
		if showing in STYLES or not showing:
			keyboard = telegram.imageKeyboard(command, showing)
		else: # it shows a removed style itself: highlight nothing, keep the way back to the original
			keyboard = telegram.imageKeyboard(command, original=True)
		telegram.editButtons(chat, message, keyboard)
		return
	sender = query["from"]
	user_id = str(sender["id"])
	chat_type = msg["chat"]["type"]
	if chat_type == "private" and not telegram_user_allowed(user_id):
		print(user_id, "is not whitelisted. Ignoring.", file=stderr)
		telegram.answerCallbackQuery(query["id"])
		return
	chat_id, message_id = str(msg["chat"]["id"]), str(msg["message_id"])
	# One press at a time per message. A double click (or two people pressing) would otherwise run twice, and the
	# second, finding the message already changed, would post a new message instead of editing this one. Every
	# return below releases the message, except the last, which hands it to the worker to release when it's done.
	claim = store.claim(chat_id, message_id)
	if not claim:
		print("[Telegram button]: this message is already being changed; ignoring the press", file=stderr)
		telegram.answerCallbackQuery(query["id"], "Still painting, one moment\u2026")
		return
	try:
		record = store.get(chat_id, message_id)
		if action in ("s", "u"): # Retry: the same #strict or #upscale request again, from the picture it was made from
			if not record or not record.get("source"):
				store.release(chat_id, message_id, claim)
				telegram.answerCallbackQuery(query["id"], "Sorry, I can't find the picture this was made from.", alert=True)
				return
			telegram.answerCallbackQuery(query["id"], "Trying again\u2026")
			user = '@' + sender["username"] if "username" in sender else '@' + sender["first_name"]
			reply_to = msg.get("reply_to_message", {}).get("message_id")
			kept_style = (record.get("current") or "").replace(store.BASE, "") or None # stays filed as it was
			print("[Telegram button]: retry", command, record["prompt"], f"(on message {message_id} in chat {chat_id})")
			button = {'action': action, 'target': '', 'style': '', 'claim': claim}
			tag = ' #strict ' if action == "s" else ' #upscale '
			return (chat_id, user, sender["first_name"], '/' + command + tag + record["prompt"], chat_type,
				str(reply_to) if reply_to else None, record["source"], kept_style, message_id, button)
		label = STYLES[style][0] if style else "original"
		if record and action == "g":
			if record["current"] == (style or store.BASE):
				store.release(chat_id, message_id, claim)
				telegram.answerCallbackQuery(query["id"], f"Already showing the {label} image")
				return
			cached = record["images"].get(style or store.BASE)
			if cached:
				keyboard = telegram.imageKeyboard(command, style)
				if telegram.editPhoto(chat_id, message_id, cached["file_id"], worker.tag_caption(cached["caption"], command), keyboard):
					store.set_current(chat_id, message_id, style) # first, so the record is right even if answering fails
					store.release(chat_id, message_id, claim)
					telegram.answerCallbackQuery(query["id"], f"Showing the {label} image")
					return
				# This message can't be edited (Telegram refused). The image is saved, so post it as a new message
				# and carry the history over, instead of paying for a new image.
				print("[Telegram button]: could not edit the message; posting the stored image as a new message", file=stderr)
				sent = telegram.sendPhoto(chat_id, cached["file_id"], worker.tag_caption(cached["caption"], command), reply_markup=keyboard)
				if sent and sent["message_id"]:
					store.carry_over(chat_id, message_id, sent["message_id"], current=style)
					telegram.answerCallbackQuery(query["id"], f"Posted the {label} image as a new message")
					store.release(chat_id, message_id, claim)
					return
				print("[Telegram button]: could not post the stored image either, generating a new one", file=stderr)
		prompt = record["prompt"] if record else originalPrompt(msg)
		if not prompt:
			print("[Telegram button]: could not find the original prompt", file=stderr)
			store.release(chat_id, message_id, claim)
			telegram.answerCallbackQuery(query["id"], "Sorry, I can't find the original prompt for this image. Please send a new prompt.", alert=True)
			return
		telegram.answerCallbackQuery(query["id"], "Remixing..." if action == "r" else f"Painting in the style of {label}..." if style else "Generating...")
		user = '@' + sender["username"] if "username" in sender else '@' + sender["first_name"]
		userRealName = sender["first_name"]
		# reply to the original prompt message if it still exists
		reply_to = msg.get("reply_to_message", {}).get("message_id")
		reply_to_id = str(reply_to) if reply_to else None
		print("[Telegram button]:", user, command, style, prompt, f"(on message {message_id} in a {chat_type} chat {chat_id})")
		# what to show while this is generated, and what to put back if it fails
		before = (record["current"] if record else style if action == "r" else "").replace(store.BASE, "")
		button = {'action': action, 'target': style, 'style': before, 'claim': claim} # the worker releases it when done
		return chat_id, user, userRealName, '/' + command + ' ' + prompt, chat_type, reply_to_id, False, style or None, message_id, button
	except BaseException:
		store.release(chat_id, message_id, claim) # don't leave the message held for minutes after an error
		raise

def poll():
	"""Telegram long polling: no web server, domain or certificate required."""
	global polling
	polling = True
	offset = None
	while True:
		updates = telegram.getUpdates(offset)
		if updates is None:
			time.sleep(5)
			continue
		for update in updates:
			offset = update['update_id'] + 1
			try:
				parsed = parseTelegram(update)
				if parsed:
					chat_id, user, userRealName, message, chat_type, message_id, file_id, style, edit_message_id, button = parsed
					startWorker('telegram', chat_id, user, message, botName, userRealName, chat_type, message_id, file_id, style, edit_message_id, button)
			except Exception as e:
				print("Error handling update:", repr(e), file=stderr)

def main(event):
	if debug:
		print(json.dumps(event, indent=4))
	inbound = event.get('body')
	uri = event.get('uri')
	if not inbound or not uri:
		# e.g. the Lambda console Test tab: nothing to process, but start-up has registered the webhook
		print("Ignoring invocation without a request body", file=stderr)
		return
	# triage request - the Great Big If
	file_id=False
	style=None
	edit_message_id=None
	button=None
	user=''
	userRealName=''

	# Telegram
	if config_telegramOutgoingWebhook and uri == urlparse(config_telegramOutgoingWebhook).path:
		service = 'telegram'
		global botName
		if 'X-Telegram-Bot-Api-Secret-Token' not in event['headers']:
			print("Telegram auth absent", file=stderr)
			return
		elif event['headers']['X-Telegram-Bot-Api-Secret-Token'] != config_telegramOutgoingToken:
			tauth_header = event['headers']['X-Telegram-Bot-Api-Secret-Token']
			print("Telegram auth failed: the X-Telegram-Bot-Api-Secret-Token header doesn't match TELEGRAM_OUTGOING_TOKEN", file=stderr)
			return
		parsed = parseTelegram(inbound)
		if not parsed:
			return
		chat_id, user, userRealName, message, chat_type, message_id, file_id, style, edit_message_id, button = parsed
	# Slack
	elif config_slackOutgoingWebhook and uri == urlparse(config_slackOutgoingWebhook).path:
		service = 'slack'
		if 'token' not in inbound:
			print(json.dumps(event['body'], indent=4))
			print("Fatal:", "Slack auth absent", file=stderr)
			return
		elif inbound['token'] != config_slackOutgoingToken:
			print(json.dumps(event['body'], indent=4))
			print("Slack auth failed: the token doesn't match SLACK_OUTGOING_TOKEN", file=stderr)
			return
		if 'type' in inbound:
			if inbound['type'] == 'url_verification':
				response = json.dumps({"challenge": inbound["challenge"]})
				print("Incoming verificarion challenge. Replying with", response, file=stderr)
				return response
			if inbound['type'] == 'event_callback':
				message_id = str(inbound["event"]["ts"])
				message = inbound['event']['text']
				message = re.sub(r'<http://.*\|([\w\.]+)>', r'\g<1>', message) # <http://dub.ax|dub.ax> becomes dub.ax
				message = re.sub(r'<(@[\w\.]+)>', r'\g<1>', message) # <@QWERTY> becomes @QWERTY
				user = '<@' + inbound['event']['user'] + '>' # ZXCVBN becomes <@ZXCVBN>
				botName = '@' + inbound['authorizations'][0]['user_id'] # QWERTY becomes @QWERTY
				chat_id = inbound['event']['channel']
				print(f"[{service}]:", service, user, message)
				# under this condition we launch a worker thread
			else:
				print(f"[{service}]: unhandled 'type'")
				return
		else:
			print(f"[{service}]: unhandled: no 'type'")
			return
	else:
		print("Unknown URI", uri, file=stderr)
		return

	t = startWorker(service, chat_id, user, message, botName, userRealName, chat_type, message_id, file_id, style, edit_message_id, button)

	#p = multiprocessing.Process(target=worker.process_request, args=(service, chat_id, user, message, botName, userRealName, chat_type, message_id, file_id))
	#p.start()

	if os.environ.get("AWS_LAMBDA_FUNCTION_NAME") is not None:
		"""
		lambda freezes the environment before the worker completes unless we wait here.
		This breaks the whole purpose of threading.
		Waiting causes the client to retry and duplicates to be recieved, unless
		we turn on async for the Amazon API Gateway by adding header X-Amz-Invocation-Type
		with value 'Event' (including quotes). This is not a final solution, because
		it breaks our ability to respond, as is required for Slack verification requests.

		Therefore, Slack is unsupported in AWS with our current architecture.
		A second Lambda function with SNS might be a good solution.
		"""
		t.join()

	return

if __name__ == '__main__':
	#multiprocessing.set_start_method('spawn')
	if os.getuid() == 0:
		print("Running as superuser. This is not recommended.", file=stderr)
	if not webhook_mode:
		if not config_telegramBotToken:
			print("Set TELEGRAM_BOT_TOKEN in the environment", file=stderr)
			exit(1)
		try:
			poll()
		except KeyboardInterrupt:
			exit(0)
	httpd = pywsgi.WSGIServer((config_ip, config_port), wsgi_handler)
	if debug:
		print("Debugging mode is on", file=stderr)
		httpd.secure_repr = False
	print(f'Opening socket on http://{config_ip}:{config_port}', file=stderr)
	try:
		httpd.serve_forever()
	except OSError as e:
		print(e, file=stderr)
		exit(1)
