"""Voice choices and speech-only discovery, without changing the saved sandbox."""
import asyncio

from textual import on, work
from textual.containers import Vertical
from textual.widgets import Button, Input, Label, Select, Static

from . import voice_input
from .tui_widgets import active_ui_owner, live_event_control, live_ui_owner


class VoiceInputFields(Vertical):
    DEFAULT_CSS = """
    VoiceInputFields { height: auto; }
    VoiceInputFields #voice-local, VoiceInputFields #voice-custom { height: auto; }
    VoiceInputFields #voice-discovery-status { height: auto; }
    """

    def __init__(self, selected):
        super().__init__(id='voice-fields', classes='spaced-form-fields')
        self.selected = selected
        self._catalogue_owner = None

    def compose(self):
        yield Label('Speech service')
        yield Select(voice_input.SOURCES, value=self.selected['voice_input_source'], allow_blank=False, id='voice-source')
        with Vertical(id='voice-local', classes='setting'):
            yield Label('Speech-to-text server port')
            yield Input(self.selected['voice_input_port'], placeholder='8081', id='voice-port')
        with Vertical(id='voice-custom', classes='setting'):
            yield Label('Transcription API base URL')
            yield Input(self.selected['voice_input_url'], placeholder='https://speech.example/v1', id='voice-url')
        yield Button('Find speech models', id='voice-discover')
        yield Static('', id='voice-discovery-status', markup=False)
        yield Select([], prompt='Choose a speech model', id='voice-catalogue')
        yield Label('Speech-to-text model ID')
        yield Input(self.selected['voice_input_model'], id='voice-model')
        yield Label('Language (optional)')
        yield Input(self.selected['voice_input_language'], placeholder='Automatic', id='voice-language')

    def on_mount(self):
        self.source_changed()

    @on(Select.Changed, '#voice-source')
    def source_changed(self, event=None):
        if not live_ui_owner(self):
            return
        if event is not None and (not live_event_control(self, event.select) or event.value != event.select.value):
            return
        self._catalogue_owner = None
        source = self.query_one('#voice-source', Select).value
        self.query_one('#voice-local').display = source == 'local'
        self.query_one('#voice-custom').display = source == 'custom'
        self.query_one('#voice-catalogue', Select).set_options([])
        self.query_one('#voice-catalogue').display = False
        self.query_one('#voice-discovery-status', Static).update('')
        self.query_one('#voice-discover', Button).disabled = False

    @on(Input.Changed, '#voice-port')
    @on(Input.Changed, '#voice-url')
    def endpoint_changed(self, event):
        if live_event_control(self, event.input) and event.value == event.input.value:
            self.source_changed()

    @on(Select.Changed, '#voice-catalogue')
    def model_chosen(self, event):
        if (live_event_control(self, event.select) and event.value is not Select.NULL
                and event.value == event.select.value):
            self.query_one('#voice-model', Input).value = str(event.value)

    def collect(self):
        return {'voice_input_source': self.query_one('#voice-source', Select).value,
                **{'voice_input_' + key: self.query_one('#voice-' + key, Input).value.strip()
                   for key in ('port', 'url', 'model', 'language')}}

    @on(Button.Pressed, '#voice-discover')
    def discover(self):
        if active_ui_owner(self):
            self._catalogue_owner = owner = object()
            current = self.collect()
            self.query_one('#voice-discover', Button).disabled = True
            self.query_one('#voice-discovery-status', Static).update('Finding speech models…')
            self.load_models(owner, current)

    @work(group='voice-discovery', exclusive=True)
    async def load_models(self, owner, current):
        try:
            models = await asyncio.to_thread(voice_input.catalogue, current['voice_input_source'],
                                            port=current['voice_input_port'], url=current['voice_input_url'])
            message = '' if models else 'No speech capability was advertised. Enter the service’s model ID manually.'
        except (ValueError, OSError) as error:
            models, message = [], str(error)
        if not live_ui_owner(self) or owner is not self._catalogue_owner:
            return
        picker = self.query_one('#voice-catalogue', Select)
        picker.set_options([(model, model) for model in models])
        picker.display = bool(models)
        self.query_one('#voice-discovery-status', Static).update(message)
        self.query_one('#voice-discover', Button).disabled = False
