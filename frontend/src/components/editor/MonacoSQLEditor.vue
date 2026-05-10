<template>
  <div ref="editorContainer" class="w-full h-full bg-bg-primary" />
</template>

<script setup lang="ts">
import { ref, watch, onMounted, onUnmounted } from 'vue'
import loader from '@monaco-editor/loader'

const props = withDefaults(defineProps<{
  modelValue: string
  dbType?: string
  readOnly?: boolean
}>(), { modelValue: '', readOnly: false })

const emit = defineEmits<{
  'update:modelValue': [val: string]
  'execute': []
}>()

const editorContainer = ref<HTMLElement | null>(null)
let editor: any = null
let monaco: any = null

const langMap: Record<string, string> = {
  mysql: 'sql', postgresql: 'pgsql', mongodb: 'json', redis: 'plaintext'
}

onMounted(async () => {
  if (!editorContainer.value) {
    console.warn('MonacoSQLEditor: editorContainer not found, retrying...')
    await new Promise(r => setTimeout(r, 100))
    if (!editorContainer.value) {
      console.error('MonacoSQLEditor: editorContainer still not found after retry')
      return
    }
  }

  loader.config({ paths: { vs: 'https://cdn.jsdelivr.net/npm/monaco-editor@0.47.0/min/vs' } })
  try {
    monaco = await loader.init()
  } catch (e) {
    console.error('Monaco loader init failed:', e)
    return
  }

  // Define custom dark theme
  monaco.editor.defineTheme('dbmanager-dark', {
    base: 'vs-dark',
    inherit: true,
    rules: [
      { token: 'keyword', foreground: '1E90FF', fontStyle: 'bold' },
      { token: 'string', foreground: '00D9A5' },
      { token: 'comment', foreground: '6B7280', fontStyle: 'italic' },
      { token: 'number', foreground: 'FFB800' },
    ],
    colors: {
      'editor.background': '#1A1A2E',
      'editor.foreground': '#EAEAEA',
      'editor.lineHighlightBackground': '#16213E',
      'editorLineNumber.foreground': '#4A5568',
      'editorLineNumber.activeForeground': '#1E90FF',
      'editor.selectionBackground': '#1E90FF33',
      'editorCursor.foreground': '#1E90FF',
      'editor.inactiveSelectionBackground': '#1E90FF1A',
    }
  })

  if (!editorContainer.value) return  // Double-check after async

  editor = monaco.editor.create(editorContainer.value, {
    value: props.modelValue,
    language: langMap[props.dbType || 'mysql'] || 'sql',
    theme: 'dbmanager-dark',
    fontSize: 13,
    fontFamily: 'JetBrains Mono, Consolas, Monaco, monospace',
    lineHeight: 22,
    minimap: { enabled: false },
    scrollBeyondLastLine: false,
    automaticLayout: true,
    readOnly: props.readOnly,
    wordWrap: 'on',
    suggestOnTriggerCharacters: true,
    quickSuggestions: true,
    padding: { top: 12, bottom: 12 },
    renderLineHighlight: 'all',
    smoothScrolling: true,
  })

  editor.onDidChangeModelContent(() => {
    emit('update:modelValue', editor.getValue())
  })

  // F5 to execute
  editor.addCommand(monaco.KeyCode.F5, () => emit('execute'))
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, () => emit('execute'))
})

watch(() => props.modelValue, (val) => {
  if (editor && editor.getValue() !== val) {
    editor.setValue(val)
  }
})

watch(() => props.dbType, (type) => {
  if (editor && monaco) {
    const lang = langMap[type || 'mysql'] || 'sql'
    monaco.editor.setModelLanguage(editor.getModel(), lang)
  }
})

onUnmounted(() => {
  editor?.dispose()
})
</script>
