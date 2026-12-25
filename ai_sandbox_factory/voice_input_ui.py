"""Voice choices and speech-only discovery, without changing the saved sandbox."""
import asyncio

from textual import on, work
from textual.containers import Vertical
from textual.widgets import Button, Input, Label, Select, Static

from . import voice_input, voice_output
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


class VoiceOutputFields(Vertical):
    DEFAULT_CSS = """
    VoiceOutputFields, VoiceOutputFields #output-local { height: auto; }
    VoiceOutputFields Static { height: auto; }
    """

    def __init__(self, selected):
        super().__init__(id='output-fields', classes='spaced-form-fields')
        self.selected = selected

    def compose(self):
        yield Label('Text-to-speech service')
        yield Select(voice_output.SOURCES, value=self.selected['voice_output_source'], allow_blank=False, id='output-source')
        with Vertical(id='output-local', classes='setting'):
            yield Label('Text-to-speech server port')
            yield Input(self.selected['voice_output_port'], placeholder='8092', id='output-port')
        for key, label in [('model', 'Text-to-speech model ID'), ('voice', 'Voice ID')]:
            yield Label(label, id='output-' + key + '-label')
            yield Input(self.selected['voice_output_' + key], id='output-' + key)
        yield OutputDiscovery(self.collect, self.set_choice)

    def on_mount(self):
        self.display = self.selected['voice_output']
        self.reset_choices()

    @on(Select.Changed, '#output-source')
    @on(Input.Changed, '#output-port')
    @on(Input.Changed, '#output-model')
    def reset_choices(self, event=None):
        if not live_ui_owner(self) or (event and (not live_event_control(self, event.control)
                                                 or event.value != event.control.value)):
            return
        self.query_one('#output-local').display = self.query_one('#output-source', Select).value == 'local'
        selected = self.collect()
        named = not voice_output.language_choice(selected['voice_output_source'], selected['voice_output_model'])
        self.query_one('#output-voice-label').display = self.query_one('#output-voice').display = named
        self.query_one(OutputDiscovery).refresh_target(selected)

    def set_choice(self, key, value):
        self.query_one('#output-' + key, Input).value = value

    def collect(self):
        return {'voice_output_source': self.query_one('#output-source', Select).value,
                **{'voice_output_' + key: self.query_one('#output-' + key, Input).value.strip()
                   for key in ('port', 'model', 'voice')}}


class OutputDiscovery(Vertical):
    """Reuse the same model and voice picker in New sandbox and Settings."""
    DEFAULT_CSS = 'OutputDiscovery, OutputDiscovery Static { height: auto; }'

    def __init__(self, collect, choose):
        super().__init__(classes='spaced-form-fields')
        self.collect, self.choose = collect, choose
        self.target = self.owner = None

    def compose(self):
        for key, action in [('model', 'Find speech output models'), ('voice', 'Find voices')]:
            if key == 'voice':
                yield Label('Speech language · server default speaker', id='output-language-label')
            yield Button(action, id='find-' + key)
            yield Select([], prompt='Choose a ' + key, id='pick-' + key)
        yield Static('', id='output-status', markup=False)
        yield Static('Use Read aloud on a reply in the Hermes Webapp to listen.', classes='setting-help')

    def refresh_target(self, selected):
        target = tuple(selected['voice_output_' + k] for k in ('source','port','model'))
        if self.target == target:
            return
        self.owner = None
        for key in ('model', 'voice'):
            if key == 'model' and self.target and self.target[:2] == target[:2]:
                continue
            picker = self.query_one('#pick-' + key, Select)
            picker.set_options([])
            picker.display = False
        language = voice_output.language_choice(target[0], target[2])
        self.query_one('#output-language-label').display = language
        self.query_one('#find-voice').display = not language
        picker = self.query_one('#pick-voice', Select)
        picker.prompt = 'Choose a language' if language else 'Choose a voice'
        if language:
            picker.set_options([(name, code) for code, name in voice_output.QWEN_LANGUAGES.items()])
            if selected['voice_output_voice'] in voice_output.QWEN_LANGUAGES:
                picker.value = selected['voice_output_voice']
            picker.display = True
        self.target = target
        self.query_one('#output-status', Static).update('')

    @on(Select.Changed, '#pick-model')
    @on(Select.Changed, '#pick-voice')
    def chosen(self, event):
        if (live_event_control(self, event.select) and event.select.display and event.value is not Select.NULL
                and event.value == event.select.value):
            self.choose(event.select.id[5:], str(event.value))

    @on(Button.Pressed, '#find-model')
    @on(Button.Pressed, '#find-voice')
    @work(group='output-discovery', exclusive=True)
    async def find(self, event):
        from . import voice_output
        if not active_ui_owner(self):
            return
        self.owner = owner = object()
        key = event.button.id[5:]
        selected = self.collect()
        source = selected['voice_output_source']
        model = selected['voice_output_model'] if key == 'voice' else ''
        status = self.query_one('#output-status', Static)
        if key == 'voice' and not model:
            status.update('Choose or enter a model ID first.')
            return
        status.update('Finding ' + key + 's…')
        try:
            rows = (await asyncio.to_thread(voice_output.discover, {'source': source, 'model': model,
                    'port': selected['voice_output_port'] if source == 'local' else ''}))['models']
            message = '' if rows else 'No results. Enter an ID manually.'
        except ValueError as error:
            message, rows = str(error), []
        if not live_ui_owner(self) or self.owner is not owner:
            return
        picker = self.query_one('#pick-' + key, Select)
        picker.set_options([(row, row) for row in rows])
        picker.display = bool(rows)
        status.update(message)
