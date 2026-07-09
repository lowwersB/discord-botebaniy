import asyncio
import os
import discord
from discord import app_commands
from discord.ext import commands
from aiohttp import web
import json
from datetime import datetime

# Настройки бота
intents = discord.Intents.default()
intents.members = True
intents.message_content = True

bot = commands.Bot(command_prefix='/', intents=intents)

# Директория для изображений (баннер, иконка и т.д.)
ASSETS_DIR = os.path.join(os.path.dirname(__file__), 'assets')
os.makedirs(ASSETS_DIR, exist_ok=True)

def _asset_path(name: str):
    # Поддерживаем png и jpg
    for ext in ('png', 'jpg', 'jpeg'):
        p = os.path.join(ASSETS_DIR, f'{name}.{ext}')
        if os.path.exists(p):
            return p
    # По умолчанию png
    return os.path.join(ASSETS_DIR, f'{name}.png')


# Файл для хранения номера тикетов и сопоставлений
TICKETS_FILE = os.path.join(os.path.dirname(__file__), 'tickets.json')
PANEL_FILE = os.path.join(os.path.dirname(__file__), 'panel.json')


def _load_tickets():
    if not os.path.exists(TICKETS_FILE):
        return {'next': 1, 'map': {}}
    try:
        with open(TICKETS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'next': 1, 'map': {}}


def _save_tickets(data):
    try:
        with open(TICKETS_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _load_panel_data():
    if not os.path.exists(PANEL_FILE):
        return {}
    try:
        with open(PANEL_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _save_panel_data(data):
    try:
        with open(PANEL_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _find_welcome_channel(guild: discord.Guild):
    names = ('welcome', 'welcome-channel', 'приветствия', 'добро-пожаловать', 'general')
    for name in names:
        ch = discord.utils.get(guild.text_channels, name=name)
        if ch:
            return ch
    # Попробуем системный канал
    if guild.system_channel and guild.system_channel.permissions_for(guild.me).send_messages:
        return guild.system_channel
    # Найдём первый канал, куда бот может отправлять сообщения
    for ch in guild.text_channels:
        if ch.permissions_for(guild.me).send_messages:
            return ch
    return None


def _has_ticket_role(member: discord.Member) -> bool:
    return any(discord.utils.get(member.roles, name=name) for name in ('× Поддержка', '× Доступ к тикетам'))


def _ticket_roles(guild: discord.Guild) -> list[discord.Role]:
    return [role for name in ('× Поддержка', '× Доступ к тикетам') if (role := discord.utils.get(guild.roles, name=name))]


@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    channel = _find_welcome_channel(guild)
    if channel is None:
        return

    banner_path = _asset_path('banner')

    embed = discord.Embed(
        title='🎉 Добро пожаловать!',
        description=(
            f'**{member.mention}**, добро пожаловать на сервер **{guild.name}**!\n'
        ),
        color=0x2F3136
    )
    if guild.icon:
        embed.set_author(name=guild.name, icon_url=guild.icon.url)

    embed.add_field(name='📝 Имя', value=f'**{member.display_name}**', inline=True)
    embed.add_field(name='🆔 ID', value=f'`{member.id}`', inline=True)
    embed.add_field(name='👥 Участников', value=f'**{guild.member_count}**', inline=True)
    embed.add_field(name='📌 Статус', value=f'**Новый участник**', inline=False)
    embed.set_thumbnail(url=member.display_avatar.url)

    now = datetime.now().strftime('%d.%m.%Y %H:%M')
    embed.set_footer(text=f'AngelWorld | Система приветствий • {now}')

    files = []
    if os.path.exists(banner_path):
        files.append(discord.File(banner_path, filename=os.path.basename(banner_path)))
        embed.set_image(url=f'attachment://{os.path.basename(banner_path)}')

    try:
        await channel.send(content=member.mention, embed=embed, files=files if files else None)
    except Exception as e:
        print(f'Ошибка отправки приветствия: {e}')


class CloseTicketView(discord.ui.View):
    def __init__(self):
        super().__init__()

    @discord.ui.button(label='Закрыть тикет', style=discord.ButtonStyle.danger)
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        author = interaction.user
        if isinstance(author, discord.Member):
            if not (author.guild_permissions.manage_channels or _has_ticket_role(author)):
                await interaction.response.send_message('У вас нет прав закрывать тикеты.', ephemeral=True)
                return

        # Открываем модальное окно для ввода причины
        await interaction.response.send_modal(CloseModal())


async def _create_ticket_channel(interaction: discord.Interaction, form_name: str, fields: dict):
    guild = interaction.guild
    author = interaction.user
    if guild is None or not isinstance(author, discord.Member):
        await interaction.response.send_message('Ошибка: команда должна выполняться на сервере.', ephemeral=True)
        return
    # Найдём или создадим категорию
    category = discord.utils.get(guild.categories, name='Tickets')
    if category is None:
        try:
            category = await guild.create_category('Tickets')
        except Exception:
            category = None

    # Получаем и резервируем следующий номер тикета
    data = _load_tickets()
    ticket_number = data.get('next', 1)
    mapping = data.get('map', {})

    chan_name = f'ticket-{ticket_number}'
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        author: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True)
    }

    for role in _ticket_roles(guild):
        overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

    try:
        # Создаём канал с именем ticket-<номер>
        channel = await guild.create_text_channel(chan_name, overwrites=overwrites, category=category)

        embed = discord.Embed(title=f'Заявка: {form_name}', description=f'Тикет #{ticket_number}', color=0x2F3136)
        embed.add_field(name='⚠️ Внимание', value='Эта форма будет получена приложением AngelWorld | Manager. Не указывайте свои пароли и прочую конфиденциальную информацию.', inline=False)

        for key, val in fields.items():
            embed.add_field(name=key, value=val or '—', inline=False)

        # Если есть иконка, прикрепляем как thumbnail
        icon_path = _asset_path('icon')
        files = []
        if os.path.exists(icon_path):
            files.append(discord.File(icon_path, filename=os.path.basename(icon_path)))
            embed.set_thumbnail(url=f'attachment://{os.path.basename(icon_path)}')

        # Сохранить информацию о тикете (номер и автор)
        mapping[str(channel.id)] = {'number': ticket_number, 'author': str(author.id), 'form': form_name}
        data['map'] = mapping
        data['next'] = ticket_number + 1
        _save_tickets(data)

        # Отправляем сообщение и прикрепляем файлы
        await channel.send(content=author.mention, embed=embed, view=CloseTicketView(), files=files if files else None)
        await interaction.response.send_message(f'Тикет создан: {channel.mention} (#{ticket_number})', ephemeral=True)
    except Exception as e:
        await interaction.response.send_message('Не удалось создать тикет: ' + str(e), ephemeral=True)


class CloseModal(discord.ui.Modal, title='Закрытие тикета'):
    reason = discord.ui.TextInput(label='Причина', required=True, style=discord.TextStyle.paragraph, max_length=1000)

    async def on_submit(self, interaction: discord.Interaction):
        # Обработать закрытие: отправить DM автору и удалить канал
        channel = interaction.channel
        guild = interaction.guild
        moderator = interaction.user

        # получить mapping
        data = _load_tickets()
        mapping = data.get('map', {})
        ticket_info = mapping.get(str(channel.id))

        ticket_number = ticket_info.get('number') if ticket_info else None
        author_id = ticket_info.get('author') if ticket_info else None
        form_type = ticket_info.get('form') if ticket_info else None

        # собрать embed для DM
        embed = discord.Embed(title='🔒 Ваш тикет закрыт', color=0x2F3136)
        server_name = guild.name if guild else 'сервер'
        if ticket_number:
            embed.add_field(name=' ', value=f'Тикет **#{ticket_number}** на сервере **{server_name}** был закрыт персоналом.', inline=False)
        else:
            embed.add_field(name=' ', value=f'Ваш тикет на сервере **AngelWorld** был закрыт персоналом.', inline=False)

        # Тип тикета
        embed.add_field(name='📂 Тип тикета', value=form_type or '—', inline=False)

        # Закрыл
        moderator_text = f'{moderator.mention}\n{moderator}'
        embed.add_field(name='🔨 Закрыл', value=moderator_text, inline=False)

        # Channel id
        embed.add_field(name='Канал тикета', value=f'`{channel.id}`', inline=False)

        # Причина
        embed.add_field(name='📝 Причина', value=self.reason.value or '—', inline=False)

        footer_time = datetime.utcnow().strftime('%d.%m.%Y • %H:%M')
        embed.set_footer(text=f'Сообщение отправлено автоматически системой тикетов. • {footer_time}')

        # отправка DM
        sent_to_user = False
        if author_id:
            try:
                user = await bot.fetch_user(int(author_id))
                await user.send(embed=embed)
                sent_to_user = True
            except Exception:
                sent_to_user = False

        # уведомление в канале и удаление
        try:
            await interaction.response.send_message('Тикет будет закрыт...', ephemeral=True)
        except Exception:
            pass

        # Обновление записи: можно переместить в архив, но просто удалить mapping
        if str(channel.id) in mapping:
            mapping.pop(str(channel.id))
            data['map'] = mapping
            _save_tickets(data)

        try:
            if sent_to_user:
                await channel.send('🔒 Тикет закрыт и пользователь уведомлён. Канал будет удалён через 5 секунд.')
            else:
                await channel.send('🔒 Тикет закрыт. Не удалось отправить личное сообщение пользователю. Канал будет удалён через 5 секунд.')
            await asyncio.sleep(5)
            await channel.delete()
        except Exception:
            pass


class HelperModal(discord.ui.Modal, title='Заявка: Набор на хелпера'):
    nick = discord.ui.TextInput(label='Ваш ник', required=True, style=discord.TextStyle.short)
    age = discord.ui.TextInput(label='Сколько вам лет?', required=True, style=discord.TextStyle.short)
    time = discord.ui.TextInput(label='Сколько времени готовы уделять серверу?', required=True, style=discord.TextStyle.short)
    experience = discord.ui.TextInput(label='Расскажите про ваш опыт', required=True, style=discord.TextStyle.paragraph)
    hours = discord.ui.TextInput(label='Сколько часов наиграли?', required=True, style=discord.TextStyle.short)

    async def on_submit(self, interaction: discord.Interaction):
        fields = {
            'Ваш ник': self.nick.value,
            'Сколько вам лет?': self.age.value,
            'Сколько времени готовы уделять серверу?': self.time.value,
            'Расскажите про ваш опыт': self.experience.value,
            'Сколько часов наиграли?': self.hours.value
        }
        await _create_ticket_channel(interaction, 'Набор на хелпера', fields)


class MediaModal(discord.ui.Modal, title='Заявка: Набор на медиа'):
    nick = discord.ui.TextInput(label='Ваш ник', required=True, style=discord.TextStyle.short)
    where = discord.ui.TextInput(label='Где планируете снимать?', required=True, style=discord.TextStyle.short)
    account = discord.ui.TextInput(label='Ссылка на аккаунт', required=True, style=discord.TextStyle.short)
    subs = discord.ui.TextInput(label='Сколько подписчиков?', required=True, style=discord.TextStyle.short)
    hours = discord.ui.TextInput(label='Сколько часов наиграли?', required=True, style=discord.TextStyle.short)

    async def on_submit(self, interaction: discord.Interaction):
        fields = {
            'Ваш ник': self.nick.value,
            'Где планируете снимать?': self.where.value,
            'Ссылка на аккаунт': self.account.value,
            'Сколько подписчиков?': self.subs.value,
            'Сколько часов наиграли?': self.hours.value
        }
        await _create_ticket_channel(interaction, 'Набор на медиа', fields)


class SpectatorModal(discord.ui.Modal, title='Заявка: Набор на спектатора'):
    nick = discord.ui.TextInput(label='Ваш ник', required=True, style=discord.TextStyle.short)
    age = discord.ui.TextInput(label='Сколько вам лет?', required=True, style=discord.TextStyle.short)
    time = discord.ui.TextInput(label='Сколько времени готовы уделять серверу?', required=True, style=discord.TextStyle.short)
    exp = discord.ui.TextInput(label='Опыт на спектаторе', required=True, style=discord.TextStyle.paragraph)

    async def on_submit(self, interaction: discord.Interaction):
        fields = {
            'Ваш ник': self.nick.value,
            'Сколько вам лет?': self.age.value,
            'Сколько времени готовы уделять серверу?': self.time.value,
            'Опыт на спектаторе': self.exp.value
        }
        await _create_ticket_channel(interaction, 'Набор на спектатора', fields)


class SupportModal(discord.ui.Modal, title='Заявка: Поддержка'):
    nick = discord.ui.TextInput(label='Ваш ник', required=True, style=discord.TextStyle.short)
    issue = discord.ui.TextInput(label='Опишите проблему', required=True, style=discord.TextStyle.paragraph)

    async def on_submit(self, interaction: discord.Interaction):
        fields = {
            'Ваш ник': self.nick.value,
            'Проблема': self.issue.value
        }
        await _create_ticket_channel(interaction, 'Поддержка', fields)


class FormSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label='Поддержка', description='Создать заявку в поддержку', emoji='🌐', value='support'),
            discord.SelectOption(label='Набор на хелпера', description='Заявка на помощника', emoji='✉️', value='helper'),
            discord.SelectOption(label='Набор на медиа', description='Заявка на медиа', emoji='🎬', value='media'),
            discord.SelectOption(label='Набор на спектатора', description='Заявка на спектатора', emoji='👁️', value='spectator')
        ]
        super().__init__(custom_id='ticket_form_select', placeholder='Выберите форму...', min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        choice = self.values[0]
        if choice == 'support':
            await interaction.response.send_modal(SupportModal())
        elif choice == 'helper':
            await interaction.response.send_modal(HelperModal())
        elif choice == 'media':
            await interaction.response.send_modal(MediaModal())
        elif choice == 'spectator':
            await interaction.response.send_modal(SpectatorModal())


class FormSelectView(discord.ui.View):
    def __init__(self, timeout: int | None = None):
        super().__init__(timeout=timeout)
        self.add_item(FormSelect())

    def is_persistent(self) -> bool:
        return self.timeout is None


def _build_ticket_panel_embed() -> discord.Embed:
    return discord.Embed(
        description='Выберите форму ниже, чтобы открыть заявку.',
        color=0x2F3136
    )


def _get_panel_channel(guild: discord.Guild) -> discord.TextChannel | None:
    channel = _find_welcome_channel(guild)
    if channel and channel.permissions_for(guild.me).send_messages:
        return channel

    for text_channel in guild.text_channels:
        if text_channel.permissions_for(guild.me).send_messages:
            return text_channel
    return None


async def _create_or_update_panel_message(guild: discord.Guild):
    panel_data = _load_panel_data()
    guild_key = str(guild.id)
    entry = panel_data.get(guild_key, {})
    embed = _build_ticket_panel_embed()
    banner_path = _asset_path('ticket')
    if os.path.exists(banner_path):
        file = discord.File(banner_path, filename=os.path.basename(banner_path))
    else:
        file = None
    view = FormSelectView(timeout=None)

    channel = None
    message = None
    if entry:
        channel = guild.get_channel(entry.get('channel_id'))
        if isinstance(channel, discord.TextChannel):
            try:
                message = await channel.fetch_message(entry.get('message_id'))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                message = None

    if message:
        try:
            if file:
                await message.edit(embed=embed, view=view)
            else:
                await message.edit(embed=embed, view=view)
            bot.add_view(FormSelectView(timeout=None))
            return
        except (discord.Forbidden, discord.HTTPException):
            message = None

    channel = _get_panel_channel(guild)
    if channel is None:
        return

    try:
        if file:
            message = await channel.send(file=file, embed=embed, view=view)
        else:
            message = await channel.send(embed=embed, view=view)
        panel_data[guild_key] = {'channel_id': channel.id, 'message_id': message.id}
        _save_panel_data(panel_data)
        bot.add_view(FormSelectView(timeout=None))
    except Exception:
        pass


@bot.event
async def on_ready():
    print(f'Бот {bot.user} готов к работе.')
    bot.add_view(FormSelectView(timeout=None))
    for guild in bot.guilds:
        await _create_or_update_panel_message(guild)
        try:
            await bot.tree.sync(guild=guild)
            print(f'App commands synced to guild {guild.name} ({guild.id}).')
        except Exception as e:
            print(f'Failed to sync app commands to guild {guild.id}: {e}')
    try:
        await bot.tree.sync()
        print('Global app commands synced.')
    except Exception as e:
        print(f'Failed to sync global app commands: {e}')


@bot.command(name='ticket_panel')
@commands.has_permissions(administrator=True)
async def ticket_panel(ctx):
    """Отправляет сообщение с кнопкой создания тикета."""
    await ctx.send('Команда устарела — используйте `/settings` (slash-команда).')


@app_commands.command(name='settings', description='Отправить панель настроек/тикетов')
@app_commands.checks.has_permissions(administrator=True)
async def settings(interaction: discord.Interaction):
    view = FormSelectView()
    embed = discord.Embed(description='Выберите форму ниже, чтобы открыть заявку.', color=0x2F3136)
    banner_path = _asset_path('ticket')
    if os.path.exists(banner_path):
        file = discord.File(banner_path, filename=os.path.basename(banner_path))
        await interaction.response.send_message(file=file, embed=embed, view=view)
    else:
        await interaction.response.send_message(embed=embed, view=view)

bot.tree.add_command(settings)


def _build_rules_embed(topic: str) -> discord.Embed:
    if topic == 'chat':
        title = '📜 Правила чата'
        description = (
            '1. Уважай других участников и не оскорбляй.\n'
            '2. Запрещена реклама без разрешения.\n'
            '3. Не флуди и не спамь.\n'
            '4. Запрещено обсуждать запрещённые темы.'
        )
    elif topic == 'game':
        title = '🎮 Правила игры'
        description = (
            '1. Запрещено использовать читы и баги.\n'
            '2. Играй честно и уважай противников.\n'
            '3. Не порти игровую зону и не ломай постройки без причины.\n'
            '4. Соблюдай решения администрации.'
        )
    else:
        title = '❌ Запрещённые модификации'
        description = (
            '1. X-Ray / Nuker / ESP.\n'
            '2. KillAura / AutoClicker / Triggerbot.\n'
            '3. SpeedHack / Fly / NoFall.\n'
            '4. Другие моды, дающие нечестное преимущество.'
        )

    embed = discord.Embed(title=title, description=description, color=0x2F3136)
    embed.set_footer(text='AngelWorld | Правила сервера')
    return embed


class RulesSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label='Правила чата', description='Основные правила общения на сервере', emoji='💬', value='chat'),
            discord.SelectOption(label='Правила игры', description='Правила поведения в игровом процессе', emoji='🎮', value='game'),
            discord.SelectOption(label='Запрещенные модификации', description='Список запрещённых читов и модификаций', emoji='🚫', value='mods')
        ]
        super().__init__(placeholder='Выберите раздел правил...', min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        choice = self.values[0]
        await interaction.response.send_message(embed=_build_rules_embed(choice), ephemeral=False)


class RulesView(discord.ui.View):
    def __init__(self, timeout: int | None = None):
        super().__init__(timeout=timeout)
        self.add_item(RulesSelect())


@app_commands.command(name='rules', description='Показать меню правил сервера')
async def rules(interaction: discord.Interaction):
    embed = discord.Embed(title='📘 Правила сервера', description='Выберите один из разделов ниже, чтобы увидеть правила.', color=0x2F3136)
    rules_image_path = _asset_path('rules')
    if os.path.exists(rules_image_path):
        file = discord.File(rules_image_path, filename=os.path.basename(rules_image_path))
        embed.set_image(url=f'attachment://{os.path.basename(rules_image_path)}')
        await interaction.response.send_message(embed=embed, view=RulesView(), file=file)
    else:
        await interaction.response.send_message(embed=embed, view=RulesView())


@app_commands.command(name='set_rules_image', description='Установить картинку для правил')
@app_commands.checks.has_permissions(administrator=True)
async def set_rules_image(interaction: discord.Interaction, image: discord.Attachment):
    if image is None:
        await interaction.response.send_message('Прикрепите изображение.', ephemeral=True)
        return

    ext = os.path.splitext(image.filename)[1] or '.png'
    safe_name = 'rules'
    path = os.path.join(ASSETS_DIR, f'{safe_name}{ext}')
    try:
        data = await image.read()
        with open(path, 'wb') as f:
            f.write(data)
        await interaction.response.send_message(f'Изображение правил сохранено как `{os.path.basename(path)}`.', ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f'Ошибка при сохранении изображения: {e}', ephemeral=True)


bot.tree.add_command(rules)
bot.tree.add_command(set_rules_image)


@bot.command(name='close')
@commands.has_permissions(manage_channels=True)
async def close_cmd(ctx):
    """Добавляет кнопку закрытия в текущий канал (для тикетов)."""
    view = CloseTicketView()
    await ctx.send('Нажмите, чтобы закрыть тикет.', view=view)


@bot.command(name='upload_asset')
@commands.has_permissions(administrator=True)
async def upload_asset(ctx, name: str):
    """Сохранить прикреплённое изображение в папку assets под именем <name> (png/jpg).
    Использование: отправьте команду вместе с прикреплённым файлом.
    Примеры имён: banner, icon, avatar
    """
    if not ctx.message.attachments:
        await ctx.send('Прикрепите изображение к сообщению команды.')
        return

    attachment = ctx.message.attachments[0]
    data = await attachment.read()
    # сохраняем с исходным расширением
    ext = os.path.splitext(attachment.filename)[1] or '.png'
    safe_name = ''.join(c for c in name if c.isalnum() or c in ('_', '-')).lower()
    path = os.path.join(ASSETS_DIR, f'{safe_name}{ext}')
    try:
        with open(path, 'wb') as f:
            f.write(data)
        await ctx.send(f'Файл сохранён как `{os.path.basename(path)}`')
    except Exception as e:
        await ctx.send('Ошибка при сохранении файла: ' + str(e))


@bot.command(name='set_avatar')
@commands.has_permissions(administrator=True)
async def set_avatar(ctx):
    """Установить аватар бота из `assets/icon.*` (если есть)."""
    icon_path = _asset_path('icon')
    if not os.path.exists(icon_path):
        await ctx.send('Иконка не найдена в assets (ожидается assets/icon.png|jpg).')
        return

    try:
        with open(icon_path, 'rb') as f:
            data = f.read()
        await bot.user.edit(avatar=data)
        await ctx.send('Аватар бота обновлён.')
    except Exception as e:
        await ctx.send('Не удалось обновить аватар: ' + str(e))

@app_commands.command(name='broadcast', description='Отправить объявление пользователям (админ)')
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(message='Текст для рассылки', role='(Опционально) роль для таргетинга')
async def broadcast(interaction: discord.Interaction, message: str, role: discord.Role | None = None):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message('Эту команду можно использовать только на сервере.', ephemeral=True)
        return

    await interaction.response.send_message(f'⚠️ Начинаю рассылку сообщений. Это может занять время.', ephemeral=True)

    members = [m for m in guild.members if not m.bot]
    if role:
        members = [m for m in members if role in m.roles]

    sent = 0
    failed = 0
    for member in members:
        try:
            await member.send(message)
            sent += 1
            await asyncio.sleep(1.0)
        except Exception:
            failed += 1

    await interaction.followup.send(f'✅ Рассылка завершена. Успешно отправлено: {sent}. Не удалось: {failed}.')

bot.tree.add_command(broadcast)

if __name__ == '__main__':
    try:
        from config import get_token
    except Exception:
        get_token = None

    token = None
    if get_token:
        token = get_token()

    if not token:
        token = os.getenv('DISCORD_TOKEN')

    if not token:
        print('Токен не найден. Установите переменную окружения DISCORD_TOKEN.')
    else:
        async def ping(request):
            return web.Response(text='OK')

        async def start_services():
            app = web.Application()
            app.add_routes([web.get('/', ping)])
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, '0.0.0.0', int(os.environ.get('PORT', 10000)))
            await site.start()
            print(f'Web ping service started on port {os.environ.get("PORT", 10000)}')

            try:
                await bot.start(token)
            finally:
                await runner.cleanup()

        asyncio.run(start_services())