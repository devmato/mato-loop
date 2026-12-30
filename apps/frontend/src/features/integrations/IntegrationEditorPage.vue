<template>
  <section :aria-busy="loading">
      <q-toolbar class="settings-detail-toolbar q-px-none q-mb-md">
        <SettingsDetailHeading :title="integration?.name || (isEditing ? 'Integration bearbeiten' : 'Integration hinzufügen')"
          back-label="Zurück zu den Integrationen" :disable="saving || testing || accessRef?.saving" :to="listRoute">
          <template #avatar><q-avatar color="primary" text-color="white" :icon="dialogIcon" /></template>
          <template #default>{{ selectedProvider?.label }} · {{ readOnly ? 'Globale Verbindung · persönliche Anmeldung' : scope === 'instance' ? 'Globale Verbindung' : 'Persönliche Verbindung' }}</template>
        </SettingsDetailHeading>
        <div class="settings-scope-actions row items-center">
          <q-btn unelevated no-caps color="primary" icon="save" label="Speichern" :loading="saving || accessRef?.saving" :disable="blocked || loading || loadFailed || testing || microsoftLoginBusy || (section === 'permissions' ? !accessRef?.canSave : !dirty)" @click="section === 'permissions' ? accessRef?.save() : save()" />
        </div>
      </q-toolbar>

      <SettingsSection v-model="section" aria-label="Integration">
        <q-tab name="settings" icon="settings" label="Einstellungen" :disable="saving || testing || accessRef?.saving" />
        <q-tab name="permissions" icon="security" label="Berechtigungen" :disable="!integration || loading || blocked || saving || testing || accessRef?.saving" />
      </SettingsSection>

      <div v-if="loadFailed" class="text-body2 app-muted" role="status">
        Die Integration konnte nicht geladen werden.
        <q-btn flat dense no-caps color="primary" label="Erneut laden" @click="load" />
      </div>
      <q-banner v-else-if="blocked && !loading" rounded class="app-surface-tonal q-mb-md">Diese Integration kann hier nicht bearbeitet werden.</q-banner>
      <q-banner v-if="readOnly" rounded class="app-surface-tonal q-mb-md">
        Die Verbindung wird global von der Administration verwaltet. Hier verbindest du nur dein eigenes Microsoft-Konto.
      </q-banner>
      <q-form v-if="!loading && !loadFailed && !blocked && !readOnly" v-show="section === 'settings'" ref="formRef" :inert="saving || testing || microsoftLoginBusy" @submit.prevent="save">
        <q-card flat class="app-surface">
        <q-card-section class="q-gutter-md">
            <q-banner v-if="['search', 'webfetch'].includes(form.integration_type)" rounded class="app-surface-tonal">
              Die Anbieter für Websuche und Webabrufe werden unabhängig voneinander in den allgemeinen Tool-Einstellungen festgelegt.
              <template #action><q-btn flat no-caps color="primary" label="Tool-Einstellungen öffnen" :to="{ name: 'admin-tools' }" /></template>
            </q-banner>
            <q-input dense
              v-model="form.name"
              outlined
              label="Name"
              maxlength="160"
              :hide-bottom-space="form.integration_type === 'microsoft365'"
              lazy-rules
              :rules="[requiredRule]"
            />
            <q-input dense
              v-if="!isWebIq && !['openscad', 'mail', 'browser', 'microsoft365'].includes(form.integration_type)"
              v-model="form.base_url"
              outlined
              :label="baseUrlLabel"
              :placeholder="baseUrlPlaceholder"
              lazy-rules
              :rules="[requiredRule, urlRule]"
            />
            <q-banner v-if="isWebIq" rounded class="app-surface-tonal">
              Microsoft Web IQ ist kostenpflichtig. Suchanfragen, Seitenadressen und Relevanzabfragen werden an Microsoft übertragen.
              Auch der Verbindungstest sendet eine Anfrage für diesen Integrationstyp.
              <span v-if="form.integration_type === 'webfetch'">Seitenabrufe liefern relevante Textauszüge mit bis zu 3000 Zeichen, keine Volltexte.</span>
              <template #action><q-btn flat no-caps color="primary" label="Web-IQ-Einrichtung" href="https://learn.microsoft.com/web-iq/get-started/authentication" target="_blank" rel="noopener noreferrer" /></template>
            </q-banner>
            <template v-if="form.integration_type === 'microsoft365'">
              <div class="row items-center no-wrap">
                <div class="text-subtitle2 col">Microsoft 365</div>
                <q-btn flat round dense icon="info_outline" aria-label="Hinweise zur Microsoft-365-Einrichtung" @click="microsoftInfoOpen = true" />
              </div>
              <div v-if="adminManagedMicrosoft" class="text-caption app-muted">
                Die ausgewählten Funktionen sind die globale Obergrenze. Jeder Benutzer wählt darunter seine eigenen Rechte aus.
              </div>
              <div>
                <div class="row q-col-gutter-md">
                  <q-input dense v-model.trim="form.microsoftTenantId" outlined hide-bottom-space label="Mandanten-ID (Tenant-ID)" class="col-12 col-sm-6" lazy-rules :rules="[requiredRule]" />
                  <q-input dense v-model.trim="form.microsoftClientId" outlined hide-bottom-space label="Anwendungs-ID (Client-ID)" class="col-12 col-sm-6" lazy-rules :rules="[requiredRule]" />
                  <AppSelect dense v-model="form.microsoftAuthFlow" outlined emit-value map-options label="Anmeldeverfahren" :class="form.microsoftAuthFlow === 'browser' ? 'col-12 col-sm-6' : 'col-12'" :options="microsoftAuthFlows" />
                  <q-input v-if="form.microsoftAuthFlow === 'browser'" dense v-model="form.microsoftClientSecret" outlined hide-bottom-space type="password" autocomplete="new-password" class="col-12 col-sm-6" :label="integration?.hasClientSecret ? 'Neues Client-Secret (optional)' : 'Client-Secret'" lazy-rules :rules="integration?.hasClientSecret && integration.config?.auth_flow === 'browser' && form.microsoftTenantId === integration.config?.tenant_id && form.microsoftClientId === integration.config?.client_id ? [] : [requiredRule]" />
                </div>
              </div>
              <q-banner v-if="showMicrosoftBrowserSetup" dense rounded class="app-surface-tonal">
                Registriere in Microsoft Entra unter <strong>Authentifizierung → Web</strong> die Rückruf-URL:
                <div v-if="microsoftCallbackUrl"><code style="overflow-wrap: anywhere">{{ microsoftCallbackUrl }}</code></div>
                <div v-else-if="generalSettings.loading" role="status">Rückruf-URL wird geladen …</div>
                <div v-else>Prüfe die öffentliche MatoLoop-URL unter <strong>Administration → Allgemein → Grundeinstellungen</strong>. Verwende HTTPS (HTTP nur für localhost).</div>
                <div class="q-mt-xs">Verwende den <strong>Wert</strong> des Client-Secrets, nicht die Secret-ID.</div>
              </q-banner>
              <div class="row q-col-gutter-sm">
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftAllowDrafts" label="E-Mail-Entwürfe in Outlook erstellen" /></div>
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftAllowSend" label="E-Mails senden" /></div>
                <div class="col-12 col-sm-6">
                  <q-toggle dense v-model="form.microsoftAllowDelete" label="E-Mails und Entwürfe löschen" />
                  <div v-if="form.microsoftAllowDelete" class="text-caption app-muted q-mt-xs">Löschen im Papierkorb kann endgültig sein.</div>
                </div>
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftReadCalendar" label="Kalender lesen" /></div>
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftWriteCalendar" label="Termine erstellen und ändern" /></div>
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftDeleteCalendar" label="Termine löschen" /></div>
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftReadTasks" label="Microsoft To Do lesen" /></div>
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftWriteTasks" label="Aufgaben, Listen und Anhänge erstellen und ändern" /></div>
                <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftDeleteTasks" label="Aufgaben, Listen und Anhänge löschen" /></div>
                <div class="col-12 col-sm-6">
                  <q-toggle
                    dense
                    v-model="form.microsoftReadFiles"
                    label="OneDrive-Dateien lesen"
                    @update:model-value="value => { if (!value) form.microsoftWriteFiles = false }"
                  />
                </div>
                <div class="col-12 col-sm-6">
                  <q-toggle
                    dense
                    v-model="form.microsoftWriteFiles"
                    label="OneDrive-Dateien bearbeiten und speichern"
                    @update:model-value="value => { if (value) form.microsoftReadFiles = true }"
                  />
                </div>
              </div>
              <div v-if="form.microsoftWriteCalendar || form.microsoftDeleteCalendar" class="text-caption app-muted">
                Termine mit Teilnehmern können Einladungen, Aktualisierungen oder Absagen versenden.
              </div>
              <div v-if="form.microsoftDeleteTasks" class="text-caption app-muted">
                Beim Löschen einer Aufgabenliste werden auch ihre Aufgaben und Anhänge gelöscht.
              </div>
              <div class="text-caption app-muted">
                Geänderte Zugangsdaten oder Zugriffsoptionen erfordern eine neue Anmeldung und setzen Zugriffsfreigaben zurück.
              </div>
              <MailSignatureEditor v-if="scope !== 'instance'" v-model="form.microsoftSignatureHtml" />
            </template>
            <template v-if="form.integration_type === 'mail'">
              <div class="text-subtitle2 text-weight-medium">Posteingang (IMAP)</div>
              <div class="row q-col-gutter-sm">
                <q-input dense v-model="form.imap_host" outlined label="IMAP-Host" class="col-12 col-sm" lazy-rules :rules="[requiredRule]" />
                <q-input dense v-model.number="form.imap_port" outlined type="number" label="IMAP-Port" class="col-5 col-sm-3" lazy-rules :rules="[portRule]" />
                <AppSelect dense v-model="form.imap_security" outlined emit-value map-options label="IMAP-Sicherheit" class="col-7 col-sm-4" :options="securityOptions" />
              </div>
              <div class="text-subtitle2 text-weight-medium">Postausgang (SMTP)</div>
              <div class="row q-col-gutter-sm">
                <q-input dense v-model="form.smtp_host" outlined label="SMTP-Host" class="col-12 col-sm" lazy-rules :rules="[requiredRule]" />
                <q-input dense v-model.number="form.smtp_port" outlined type="number" label="SMTP-Port" class="col-5 col-sm-3" lazy-rules :rules="[portRule]" />
                <AppSelect dense v-model="form.smtp_security" outlined emit-value map-options label="SMTP-Sicherheit" class="col-7 col-sm-4" :options="securityOptions" />
              </div>
              <q-input dense v-model="form.username" outlined label="Benutzername" lazy-rules :rules="[requiredRule]" />
              <q-input dense v-model="form.from_address" outlined type="email" label="Fester Absender" hint="Diese Absenderadresse wird für ausgehende E-Mails verwendet." lazy-rules :rules="[requiredRule, emailRule]" />
              <q-input dense v-model="form.signature" outlined type="textarea" autogrow maxlength="10000" label="Signatur (optional)" hint="Wird bei neuen E-Mails einmal als bearbeitbarer Mailtext eingefügt." />
              <q-input dense
                v-model="form.password"
                outlined
                type="password"
                :label="integration?.hasCredential ? 'Neues Passwort (optional)' : 'Passwort'"
                :hint="integration?.hasCredential ? 'Leer lassen, um das gespeicherte Passwort beizubehalten.' : ''"
                lazy-rules
                :rules="isEditing ? [] : [requiredRule]"
              />
            </template>
            <q-banner
              v-if="['recipes', 'documents', 'coding', 'infrastructure', 'webfetch'].includes(form.integration_type) && form.base_url.trim().toLowerCase().startsWith('http://')"
              dense
              rounded
              class="app-surface-tonal"
              role="alert"
            >
              <template #avatar><q-icon name="warning_amber" color="warning" /></template>
              HTTP überträgt Zugangsdaten unverschlüsselt. Verwende es nur in einem vertrauenswürdigen lokalen Netz.
            </q-banner>
            <q-banner v-if="form.integration_type === 'music'" rounded class="app-surface-tonal">
              <template #avatar><q-icon name="library_music" color="primary" /></template>
              <div class="text-weight-medium">SonoBin verbinden</div>
              <div class="text-caption q-mt-xs">Gib die SonoBin-Basis-URL ein. Der MCP-Endpunkt wird automatisch ergänzt.</div>
              <div class="text-caption">Verwende einen in SonoBin erstellten MCP-Token oder den konfigurierten statischen Bearer-Token.</div>
              <div class="text-caption q-mt-xs">Nur für Audiodateien im Chat: Der Token braucht SonoBin-Adminrechte, und in SonoBin muss <code>SONOBIN_MCP_PUBLIC_BASE_URL</code> gesetzt sein.</div>
            </q-banner>
            <div v-if="['openscad', 'browser'].includes(form.integration_type)" class="row items-start q-col-gutter-sm">
              <AppSelect dense
                v-model="form.executionAgentId"
                class="col"
                outlined
                emit-value
                map-options
                label="Computer"
                :options="executionAgentOptions"
                :loading="executionAgents.loading"
                lazy-rules
                :rules="[requiredRule]"
                @update:model-value="invalidateDiscovery"
              >
                <template #no-option>
                  <q-item>
                    <q-item-section class="app-muted">Kein Computer eingerichtet</q-item-section>
                  </q-item>
                </template>
              </AppSelect>
              <div v-if="form.integration_type === 'openscad'" class="col-auto q-pt-sm">
                <q-btn
                  outline
                  dense
                  no-caps
                  color="primary"
                  icon="search"
                  label="Erkennen"
                  :disable="!form.executionAgentId || executionAgents.byId(form.executionAgentId)?.updateRequired"
                  :loading="discovering"
                  @click="discoverOpenScad"
                />
              </div>
            </div>
            <q-input dense
              v-if="form.integration_type === 'openscad'"
              v-model="form.binaryPath"
              outlined
              label="Binary-Pfad"
              hint="Absoluter Pfad zur OpenSCAD-Binärdatei."
              lazy-rules
              :rules="[requiredRule, absolutePathRule]"
            />
            <q-banner
              v-if="form.integration_type === 'openscad' && discovery"
              dense
              rounded
              class="app-surface-tonal"
              role="status"
              aria-live="polite"
            >
              <div class="text-weight-medium">{{ discoveryStatus }}</div>
              <div v-if="discovery.version" class="text-caption q-mt-xs">Version: {{ discovery.version }}</div>
              <div class="text-caption">
                Headless-Vorschau {{ discovery.headlessPreview ? 'verfügbar' : 'nicht verfügbar' }}
              </div>
            </q-banner>
            <q-input dense
              v-if="['calendar', 'support'].includes(form.integration_type)"
              v-model="form.username"
              outlined
              label="Benutzername"
              lazy-rules
              :rules="[requiredRule]"
            />
            <q-input dense
              v-if="['calendar', 'support'].includes(form.integration_type)"
              v-model="form.password"
              outlined
              type="password"
              :label="integration?.hasCredential ? 'Neues Passwort (optional)' : 'Passwort'"
              :hint="integration?.hasCredential ? 'Leer lassen, um das gespeicherte Passwort beizubehalten.' : ''"
              lazy-rules
              :rules="isEditing ? [] : [requiredRule]"
            />
            <template v-if="form.integration_type === 'coding'">
              <q-input dense
                v-model="form.username"
                outlined
                label="Benutzername"
                lazy-rules
                :rules="[requiredRule]"
              />
              <q-input dense
                v-model="form.password"
                outlined
                type="password"
                :label="integration?.hasCredential ? 'Neues Passwort (optional)' : 'Passwort (optional)'"
                :hint="integration?.hasCredential ? 'Leer lassen, um das gespeicherte Passwort beizubehalten.' : ''"
                :disable="form.removePassword"
              />
              <q-toggle dense
                v-if="isEditing && integration?.hasCredential"
                v-model="form.removePassword"
                color="negative"
                label="Gespeichertes Passwort entfernen"
                @update:model-value="form.password = ''"
              />
            </template>
            <q-input dense
              v-if="form.integration_type === 'knowledge'"
              v-model="form.token_id"
              outlined
              :label="integration?.hasCredential ? 'Neue Token-ID (optional)' : 'Token-ID'"
              :hint="integration?.hasCredential ? 'Leer lassen, um den gespeicherten API-Token beizubehalten.' : 'API-Token aus dem BookStack-Benutzerprofil.'"
              lazy-rules
              :rules="isEditing ? [tokenPairRule] : [requiredRule]"
            />
            <q-input dense
              v-if="['recipes', 'documents'].includes(form.integration_type)"
              v-model="form.token"
              outlined
              type="password"
              :label="integration?.hasCredential ? 'Neuer API-Token (optional)' : 'API-Token'"
              :hint="integration?.hasCredential ? 'Leer lassen, um den gespeicherten API-Token beizubehalten.' : form.integration_type === 'documents' ? 'API-Token eines Paperless-ngx-Kontos mit den benötigten Dokumentrechten.' : 'Langlebiger API-Token aus dem Mealie-Benutzerprofil.'"
              lazy-rules
              :rules="isEditing ? [] : [requiredRule]"
            />
            <q-input dense
              v-if="form.integration_type === 'infrastructure' || isJina || isWebIq"
              v-model="form.apiKey"
              outlined
              type="password"
              :label="hasApiKey ? 'Neuer API-Schlüssel (optional)' : 'API-Schlüssel'"
              :hint="isWebIq ? (hasApiKey ? 'Leer lassen, um den gespeicherten Schlüssel beizubehalten.' : 'API-Schlüssel deiner Microsoft-Web-IQ-App.') : isJina ? (hasApiKey ? 'Leer lassen, um den gespeicherten Schlüssel beizubehalten.' : 'Optional, beispielsweise für höhere Jina-Kontingente.') : 'Unter Arcane → Einstellungen → API Keys erstellen. Für die gewünschten Umgebungen Docker-Rechte vergeben.'"
              :disable="isJina && form.removeApiKey"
              lazy-rules
              :rules="isEditing || isJina ? [] : [requiredRule]"
            />
            <q-toggle v-if="isJina && hasApiKey" v-model="form.removeApiKey" color="negative" label="Gespeicherten API-Schlüssel entfernen" />
            <q-input v-if="isWebIq" v-model.number="form.readerTimeout" outlined type="number" min="1" :max="webIqTimeoutMax" label="Standardzeitlimit" suffix="Sekunden" :rules="[value => Number.isInteger(value) && value >= 1 && value <= webIqTimeoutMax || `1 bis ${webIqTimeoutMax} Sekunden eingeben.`]" />
            <template v-if="isJina">
              <q-input v-model.number="form.readerTimeout" outlined type="number" min="1" max="120" label="Standardzeitlimit" suffix="Sekunden" :rules="[value => Number.isInteger(value) && value >= 1 && value <= 120 || '1 bis 120 Sekunden eingeben.']" />
              <q-toggle v-model="form.removeOverlay" color="primary" label="Overlays standardmäßig entfernen" />
              <div class="text-caption app-muted">Entfernt überlagernde Elemente, erteilt aber keine Zustimmung. Sprache: persönliche Grundeinstellungen; Abrufmodus: automatisch, vom Agenten je Abruf änderbar.</div>
              <q-separator />
              <div class="text-subtitle2">Cookies</div>
              <div class="text-body2 app-muted">Verschlüsselt gespeichert und nur für den exakten Zielhost über HTTPS verwendet. Die Reader-Instanz erhält diese Cookies; alle berechtigten Benutzer dieser globalen Verbindung können sie nutzen. Keine persönlichen Login-Sitzungen hinterlegen.</div>
              <div class="text-caption app-muted">Passende Cookies verwenden den Browser-Modus ohne Cache. „Automatisch“ wählt ihn dafür; „curl“ ist mit diesen Cookies nicht verfügbar.</div>
              <div class="text-caption app-muted">Reader kann rohe Zeichen wie +, / oder = in Cookie-Werten nicht unverändert übertragen. Solche Werte werden abgelehnt. Werte nicht selbst umkodieren.</div>
              <div v-if="integration?.hasCookies" class="text-caption">Gespeicherte Zielhosts: {{ integration.config.cookieDomains.join(', ') }}. Werte werden nicht angezeigt. Neue Cookies ersetzen alle gespeicherten Cookies; ohne neue Angaben bleiben sie erhalten.</div>
              <q-toggle v-if="integration?.hasCookies" v-model="form.removeCookies" color="negative" label="Gespeicherte Cookies entfernen" />
              <div v-for="(cookie, index) in form.cookies" :key="index" class="row items-start q-col-gutter-sm">
                <q-input v-model.trim="cookie.domain" class="col-12 col-md-4" outlined label="Zielhost" placeholder="www.golem.de" maxlength="253" :rules="[requiredRule]" :disable="form.removeCookies" />
                <q-input v-model.trim="cookie.name" class="col-12 col-md-3" outlined label="Cookie-Name" maxlength="256" :rules="[requiredRule]" :disable="form.removeCookies" />
                <q-input v-model="cookie.value" class="col-10 col-md-4" outlined type="password" label="Cookie-Wert" maxlength="8192" :rules="[requiredRule]" :disable="form.removeCookies" autocomplete="off" />
                <div class="col-2 col-md-1"><q-btn flat round icon="delete_outline" aria-label="Neuen Cookie verwerfen" @click="form.cookies.splice(index, 1)" /></div>
              </div>
              <q-btn outline no-caps icon="add" label="Cookie hinzufügen" :disable="form.removeCookies || form.cookies.length >= 50" @click="form.cookies.push({ domain: '', name: '', value: '' })" />
            </template>
            <q-input dense
              v-if="form.integration_type === 'music'"
              v-model="form.bearerToken"
              outlined
              type="password"
              :label="integration?.hasCredential ? 'Neuer Bearer-Token (optional)' : 'Bearer-Token'"
              :hint="integration?.hasCredential ? 'Leer lassen, um den gespeicherten Token beizubehalten.' : ''"
              lazy-rules
              :rules="isEditing ? [] : [requiredRule]"
            />
            <q-input dense
              v-if="form.integration_type === 'knowledge'"
              v-model="form.token_secret"
              outlined
              type="password"
              :label="integration?.hasCredential ? 'Neues Token-Secret (optional)' : 'Token-Secret'"
              lazy-rules
              :rules="isEditing ? [tokenPairRule] : [requiredRule]"
            />
            <q-toggle dense v-model="form.enabled" color="primary" label="Integration aktivieren" />
            <template v-if="form.integration_type === 'browser'">
              <p class="text-caption app-muted">Jeder Chat erhält einen eigenen Browser mit getrennten Tabs und Anmeldungen. Beim Schließen des Browsers gehen diese verloren. Agenten können ihn auch ohne geöffnete Browser-App nutzen; Integrationsauswahl und Werkzeugrechte bleiben maßgeblich.</p>
              <q-btn v-if="integration?.id" outline no-caps icon="terminal" label="Browser einrichten / Status anzeigen" :disable="configuredComputer?.updateRequired" @click="setupOpen = true" />
              <div v-else class="text-caption">Nach dem Speichern kannst du die Einrichtung öffnen.</div>
            </template>
        </q-card-section>
        <template v-if="!adminManagedMicrosoft">
          <q-separator />
          <q-card-section>
            <q-btn outline no-caps icon="network_check" label="Verbindung testen" :loading="testing" :disable="!integration || saving || dirty || microsoftLoginBusy || configuredComputer?.updateRequired" @click="testConnection" />
            <div v-if="!integration || dirty" class="text-caption app-muted q-mt-sm">Speichere die Konfiguration vor dem Verbindungstest.</div>
            <div v-if="testResult" class="text-body2 q-mt-sm" role="status">{{ testResult }}</div>
          </q-card-section>
        </template>
        </q-card>
      </q-form>
      <q-card v-if="readOnly" v-show="section === 'settings'" flat class="app-surface q-mt-md">
        <q-card-section class="q-gutter-md">
          <div>
            <div class="text-subtitle2">Persönliche Microsoft-365-Rechte</div>
            <div class="text-caption app-muted">Du kannst nur Rechte wählen, die die Administration für diese Verbindung freigegeben hat.</div>
          </div>
          <div class="row q-col-gutter-sm">
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftAllowDrafts" label="E-Mail-Entwürfe in Outlook erstellen" :disable="!globallyAllowed('allow_drafts')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftAllowSend" label="E-Mails senden" :disable="!globallyAllowed('allow_send')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftAllowDelete" label="E-Mails und Entwürfe löschen" :disable="!globallyAllowed('allow_delete')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftReadCalendar" label="Kalender lesen" :disable="!globallyAllowed('read_calendar')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftWriteCalendar" label="Termine erstellen und ändern" :disable="!globallyAllowed('write_calendar')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftDeleteCalendar" label="Termine löschen" :disable="!globallyAllowed('delete_calendar')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftReadTasks" label="Microsoft To Do lesen" :disable="!globallyAllowed('read_tasks')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftWriteTasks" label="Aufgaben, Listen und Anhänge erstellen und ändern" :disable="!globallyAllowed('write_tasks')" /></div>
            <div class="col-12 col-sm-6"><q-toggle dense v-model="form.microsoftDeleteTasks" label="Aufgaben, Listen und Anhänge löschen" :disable="!globallyAllowed('delete_tasks')" /></div>
            <div class="col-12 col-sm-6">
              <q-toggle dense v-model="form.microsoftReadFiles" label="OneDrive-Dateien lesen" :disable="!globallyAllowed('read_files')" @update:model-value="value => { if (!value) form.microsoftWriteFiles = false }" />
            </div>
            <div class="col-12 col-sm-6">
              <q-toggle dense v-model="form.microsoftWriteFiles" label="OneDrive-Dateien bearbeiten und speichern" :disable="!form.microsoftReadFiles || !globallyAllowed('write_files')" />
            </div>
          </div>
          <template v-if="form.microsoftReadFiles">
            <AppSelect
              v-model="form.microsoftFileAccess"
              dense outlined emit-value map-options
              label="OneDrive-Zugriff"
              :options="microsoftFileAccessOptions"
            />
            <OneDriveFolderPicker
              v-if="form.microsoftFileAccess === 'folders'"
              v-model="form.microsoftFileFolders"
              :account-id="integration.id"
              :available="oneDriveTreeAvailable"
            />
            <div v-else class="text-caption app-muted">
              MatoLoop kann auf alle Dateien und Ordner deines OneDrives zugreifen. Freigaben aus anderen OneDrives sind nicht enthalten.
            </div>
          </template>
          <div>
            <div class="text-subtitle2">Persönliche E-Mail-Signatur</div>
            <div class="text-caption app-muted">Die Signatur gehört zu deinem Microsoft-Konto und wird nicht global verwaltet.</div>
          </div>
          <MailSignatureEditor v-model="form.microsoftSignatureHtml" />
          <q-btn outline no-caps icon="network_check" label="Verbindung testen" :loading="testing" :disable="saving || microsoftLoginBusy" @click="testConnection" />
          <div v-if="testResult" class="text-body2 q-mt-sm" role="status">{{ testResult }}</div>
        </q-card-section>
      </q-card>
      <Microsoft365Login v-if="integration?.integrationType === 'microsoft365' && !adminManagedMicrosoft && !loading && !loadFailed && !blocked" v-show="section === 'settings'" :key="integration.id" :integration="integration" :disabled="dirty || saving || testing" @busy="microsoftLoginBusy = $event" @changed="load" />
      <IntegrationAccessPage v-if="integration && accessOpened && !loading && !loadFailed && !blocked" v-show="section === 'permissions'" ref="accessRef" :key="integration.id" embedded />
      <q-inner-loading :showing="loading" />
      <q-dialog v-model="microsoftInfoOpen" :transition-duration="0" :maximized="$q.screen.lt.sm" aria-labelledby="microsoft-info-title">
        <q-card class="app-surface column no-wrap full-width" style="max-width: 40rem">
          <q-card-section class="row items-center no-wrap">
            <h2 id="microsoft-info-title" class="text-h6 col q-my-none">Microsoft 365 einrichten</h2>
            <q-btn v-close-popup flat round dense icon="close" aria-label="Dialog schließen" />
          </q-card-section>
          <q-separator />
          <q-card-section class="col scroll">
            <h3 class="text-subtitle2 q-mt-none q-mb-sm">Entra-App</h3>
            <p>Registriere in Microsoft Entra eine App mit der delegierten Berechtigung <code>Mail.Read</code>. Der Zugriff gilt für dein eigenes Firmen-/Schulkonto; freigegebene Postfächer werden nicht unterstützt.</p>
            <h3 class="text-subtitle2 q-mb-sm">Anmeldung</h3>
            <p v-if="form.microsoftAuthFlow === 'device_code'">Aktiviere in der Entra-App „Öffentliche Clientflows zulassen“. Kein Client-Secret und keine Rückruf-URL nötig. Firmenrichtlinien können dieses Verfahren sperren.</p>
            <p v-else>Die Rückruf-URL und den Hinweis zum Client-Secret findest du direkt unter dem Anmeldeverfahren.</p>
            <p v-if="scope === 'instance'">Speichere die globale Konfiguration. Jeder Benutzer meldet sich anschließend unter seinen persönlichen Integrations-Einstellungen bei Microsoft an.</p>
            <p v-else>Speichere zuerst die Einstellungen und melde dich danach bei Microsoft an.</p>
            <h3 class="text-subtitle2 q-mb-sm">Optionale Zugriffe</h3>
            <ul class="q-pl-md q-my-sm">
              <li>Entwürfe, Versand und Löschen: <code>Mail.ReadWrite</code> statt <code>Mail.Read</code>; auch größere Versandanhänge werden über einen Entwurf hochgeladen. MatoLoop schaltet die Aktionen separat frei.</li>
              <li>Versand: zusätzlich <code>Mail.Send</code>. Der Agent benötigt eine passende Versandfreigabe.</li>
              <li>Kalender lesen: <code>Calendars.Read</code>. Termine erstellen, ändern oder löschen: stattdessen <code>Calendars.ReadWrite</code>.</li>
              <li>Microsoft To Do lesen: <code>Tasks.Read</code>. Aufgaben, Listen, Checklisten, Links und Anhänge ändern oder löschen: stattdessen <code>Tasks.ReadWrite</code>.</li>
              <li>OneDrive lesen: <code>Files.Read</code>. Bearbeiten und Speichern: stattdessen <code>Files.ReadWrite</code>. Wähle in deinen persönlichen Einstellungen einzelne Ordner oder das gesamte eigene OneDrive.</li>
            </ul>
          </q-card-section>
        </q-card>
      </q-dialog>
  <BrowserSetupDialog v-if="setupOpen && integration?.id && !configuredComputer?.updateRequired" v-model="setupOpen" :integration-id="integration.id" :interactive="!['win32', 'darwin'].includes(configuredComputer?.platform)" />
  </section>
</template>

<script setup>
import SettingsSection from 'src/features/settings/SettingsSection.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import SettingsDetailHeading from 'src/features/settings/SettingsDetailHeading.vue'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { useConfirm } from 'src/composables/confirm'
import { useGeneralSettingsStore } from 'src/features/settings/general-settings-store'
import { useAuthStore } from 'stores/auth'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { useIntegrationStore } from 'stores/integrations'
import BrowserSetupDialog from 'src/features/browser/BrowserSetupDialog.vue'
import IntegrationAccessPage from './IntegrationAccessPage.vue'
import Microsoft365Login from './Microsoft365Login.vue'
import OneDriveFolderPicker from 'src/features/onedrive/OneDriveFolderPicker.vue'
import MailSignatureEditor from 'src/features/mail/MailSignatureEditor.vue'
import { agentOption } from 'src/features/computers/display'
import { providersForType, integrationTypes as allIntegrationTypes } from './configuration'

defineOptions({ name: 'IntegrationEditorPage' })

const $q = useQuasar()
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const { confirm } = useConfirm()
const generalSettings = useGeneralSettingsStore()
const integrations = useIntegrationStore()
const integration = ref(null)
const loading = ref(false)
const loadFailed = ref(false)
const saved = ref('')
const testing = ref(false)
const testResult = ref('')
const scope = computed(() => String(route.name).startsWith('admin-') ? 'instance' : 'personal')
const listRoute = computed(() => ({
  name: scope.value === 'instance' ? 'admin-integrations' : 'settings-integrations', query: { tab: 'management' }
}))
const isEditing = computed(() => Boolean(route.params.integrationId))
const delegatedMicrosoft = computed(() => integration.value?.integrationType === 'microsoft365'
  && integration.value?.scope === 'instance'
  && integration.value?.userScoped === true)
const readOnly = computed(() => scope.value === 'personal' && delegatedMicrosoft.value)
// The tree needs a saved OneDrive grant and a token that includes the Files scope.
const oneDriveTreeAvailable = computed(() => readOnly.value
  && integration.value?.authStatus === 'authorized'
  && integration.value?.config?.read_files === true)
const section = computed({
  get: () => isEditing.value && route.query.tab === 'permissions' ? 'permissions' : 'settings',
  set: (tab) => router.replace({ query: { ...route.query, tab } })
})
const accessRef = ref(null)
const accessOpened = ref(false)
const blocked = computed(() => (
  scope.value === 'instance' && !auth.isAdmin
  || !readOnly.value && !integrations.adapterAvailable(form.provider_type, scope.value)
  || isEditing.value && !integration.value
))
const dirty = computed(() => Boolean(saved.value) && JSON.stringify(form) !== saved.value)
let loadVersion = 0
const executionAgents = useExecutionAgentStore()
const formRef = ref(null)
const saving = ref(false)
const setupOpen = ref(false)
const microsoftInfoOpen = ref(false)
const microsoftLoginBusy = ref(false)
const microsoftAuthFlows = [
  { label: 'Gerätecode (ohne Client-Secret)', value: 'device_code' },
  { label: 'Browser-Anmeldung (mit Client-Secret)', value: 'browser' }
]
const microsoftFileAccessOptions = [
  { label: 'Nur ausgewählte Ordner', value: 'folders' },
  { label: 'Alle Ordner in meinem OneDrive', value: 'all' }
]
const baseUrlLabel = computed(
  () => `${selectedProvider.value?.label}-Basis-URL`
)
const baseUrlPlaceholder = computed(
  () => selectedProvider.value?.placeholder
)
const requiresHttps = computed(() => !['search', 'recipes', 'documents', 'coding', 'support', 'infrastructure', 'webfetch'].includes(form.integration_type))
const dialogIcon = computed(() => ({ documents: 'description', coding: 'code', mail: 'mail', microsoft365: 'mail', support: 'confirmation_number', music: 'library_music', infrastructure: 'dns', openscad: 'view_in_ar', browser: 'web' })[form.integration_type] || 'extension')
const securityOptions = [
  { label: 'TLS', value: 'tls' },
  { label: 'STARTTLS', value: 'starttls' }
]
const configuredComputer = computed(() => executionAgents.byId(integration.value?.executionAgentId || integration.value?.config?.executionAgentId))
const executionAgentOptions = computed(() => {
  const options = executionAgents.items.map(agentOption)
  if (form.executionAgentId && !executionAgents.byId(form.executionAgentId)) {
    options.unshift({ label: 'Nicht verfügbarer Computer', value: form.executionAgentId })
  }
  return options
})
const form = reactive(defaultForm())
const adminManagedMicrosoft = computed(() => scope.value === 'instance' && form.integration_type === 'microsoft365')
const showMicrosoftBrowserSetup = computed(() => adminManagedMicrosoft.value && form.microsoftAuthFlow === 'browser')
const microsoftCallbackUrl = computed(() => {
  const base = generalSettings.effectivePublicBaseUrl
  if (!base || generalSettings.loading || generalSettings.loadFailed) return ''
  const { protocol, hostname } = new URL(base)
  if (protocol !== 'https:' && !(protocol === 'http:' && hostname === 'localhost')) return ''
  return `${base}/api/integrations/microsoft365/oauth/callback`
})
const selectedProvider = computed(() => providersForType(form.integration_type).find(item => item.provider === form.provider_type))
const isWebIq = computed(() => ['webiq', 'webiq_search'].includes(form.provider_type))
const webIqTimeoutMax = computed(() => form.provider_type === 'webiq_search' ? 35 : 120)
const isJina = computed(() => form.provider_type === 'jina')
const hasApiKey = computed(() => isJina.value ? integration.value?.hasApiKey ?? integration.value?.hasCredential : integration.value?.hasCredential)
const discovering = ref(false)
const discovery = ref(null)
let discoveryVersion = 0
const discoveryStatus = computed(() => {
  const availability = discovery.value?.availability ?? discovery.value?.available
  const available = availability === true || availability === 'available'
  return available ? 'OpenSCAD wurde gefunden.' : 'OpenSCAD wurde nicht gefunden.'
})

function globallyAllowed(field) {
  return integration.value?.globalConfig?.[field] === true
}

function defaultForm() {
  return {
    integration_type: 'search',
    provider_type: 'searxng',
    name: 'SearXNG',
    base_url: '',
    username: '',
    password: '',
    removePassword: false,
    imap_host: '',
    imap_port: 993,
    imap_security: 'tls',
    smtp_host: '',
    smtp_port: 465,
    smtp_security: 'tls',
    from_address: '',
    signature: '',
    microsoftTenantId: '',
    microsoftClientId: '',
    microsoftAuthFlow: 'device_code',
    microsoftClientSecret: '',
    microsoftAllowDrafts: false,
    microsoftAllowSend: false,
    microsoftAllowDelete: false,
    microsoftSignatureHtml: '',
    microsoftReadCalendar: false,
    microsoftWriteCalendar: false,
    microsoftDeleteCalendar: false,
    microsoftReadTasks: false,
    microsoftWriteTasks: false,
    microsoftDeleteTasks: false,
    microsoftReadFiles: false,
    microsoftWriteFiles: false,
    microsoftFileAccess: 'folders',
    microsoftFileFolders: [],
    token_id: '',
    token_secret: '',
    token: '',
    apiKey: '',
    removeApiKey: false,
    readerTimeout: 90,
    removeOverlay: false,
    cookies: [],
    removeCookies: false,
    bearerToken: '',
    executionAgentId: null,
    binaryPath: '/usr/bin/openscad',
    enabled: true
  }
}


async function fetchComputers() {
  try {
    await executionAgents.fetchAll()
  } catch {
    // The central API interceptor displays the error as a toast.
  }
}

function requiredRule(value) {
  return Boolean(String(value || '').trim()) || 'Pflichtfeld'
}

function absolutePathRule(value) {
  return String(value || '').trim().startsWith('/') || 'Bitte gib einen absoluten Pfad ein.'
}

function portRule(value) {
  const port = Number(value)
  return (Number.isInteger(port) && port >= 1 && port <= 65535) || 'Bitte gib einen gültigen Port ein.'
}

function emailRule(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(String(value || '')) || 'Bitte gib eine gültige E-Mail-Adresse ein.'
}

async function discoverOpenScad() {
  if (!form.executionAgentId || discovering.value) return
  const version = ++discoveryVersion
  const executionAgentId = form.executionAgentId
  discovering.value = true
  try {
    const result = await integrations.discoverOpenScad(executionAgentId)
    if (
      version !== discoveryVersion
      || blocked.value
      || form.integration_type !== 'openscad'
      || form.executionAgentId !== executionAgentId
    ) return
    discovery.value = result
    const path = result?.executablePath
    if (path) form.binaryPath = path
  } catch {
    if (version === discoveryVersion) discovery.value = null
  } finally {
    if (version === discoveryVersion) discovering.value = false
  }
}

function invalidateDiscovery() {
  discoveryVersion += 1
  discovering.value = false
  discovery.value = null
}

function tokenPairRule() {
  const hasId = Boolean(String(form.token_id || '').trim())
  const hasSecret = Boolean(form.token_secret)
  if (hasId === hasSecret) return true
  return 'Bitte Token-ID und Token-Secret gemeinsam angeben oder beide leer lassen.'
}

function urlRule(value) {
  const label = selectedProvider.value.label
  try {
    const protocol = new URL(value).protocol
    const allowed = requiresHttps.value
      ? protocol === 'https:'
      : ['http:', 'https:'].includes(protocol)
    return allowed || (requiresHttps.value
      ? `${label} erfordert eine HTTPS-URL.`
      : 'Bitte gib eine gültige HTTP-URL ein.')
  } catch {
    return requiresHttps.value
      ? `${label} erfordert eine gültige HTTPS-URL.`
      : 'Bitte gib eine gültige HTTP-URL ein.'
  }
}

async function save() {
  if (blocked.value || loading.value || saving.value || testing.value || microsoftLoginBusy.value || loadFailed.value) return
  if (formRef.value && !await formRef.value.validate()) return
  if (
    readOnly.value && form.microsoftReadFiles
    && form.microsoftFileAccess === 'folders' && !form.microsoftFileFolders.length
  ) return
  integrations.selectScope(scope.value)
  const previousIds = new Set(integrations.configuredIntegrations.map((item) => item.id))
  saving.value = true
  try {
    if (form.integration_type === 'browser') {
      await integrations.saveBrowser(integration.value?.id, {
        name: form.name.trim(), executionAgentId: form.executionAgentId, enabled: form.enabled, config: {}
      })
    } else if (form.integration_type === 'openscad') {
      const payload = {
        executionAgentId: form.executionAgentId,
        name: form.name.trim(),
        config: { binaryPath: form.binaryPath.trim() },
        enabled: form.enabled
      }
      if (integration.value) await integrations.updateOpenScad(integration.value.id, payload)
      else await integrations.createOpenScad(payload)
    } else if (form.integration_type === 'microsoft365' && readOnly.value) {
      await integrations.updateMicrosoft365Preferences(integration.value.id, {
        signature_html: form.microsoftSignatureHtml,
        allow_drafts: form.microsoftAllowDrafts,
        allow_send: form.microsoftAllowSend,
        allow_delete: form.microsoftAllowDelete,
        read_calendar: form.microsoftReadCalendar,
        write_calendar: form.microsoftWriteCalendar,
        delete_calendar: form.microsoftDeleteCalendar,
        read_tasks: form.microsoftReadTasks,
        write_tasks: form.microsoftWriteTasks,
        delete_tasks: form.microsoftDeleteTasks,
        read_files: form.microsoftReadFiles, write_files: form.microsoftWriteFiles,
        file_access: form.microsoftFileAccess,
        file_folders: form.microsoftFileFolders
      })
    } else if (form.integration_type === 'microsoft365') {
      const payload = {
        name: form.name.trim(), enabled: form.enabled,
        config: {
          tenant_id: form.microsoftTenantId, client_id: form.microsoftClientId, auth_flow: form.microsoftAuthFlow,
          allow_drafts: form.microsoftAllowDrafts, allow_send: form.microsoftAllowSend,
          allow_delete: form.microsoftAllowDelete, signature_html: form.microsoftSignatureHtml,
          read_calendar: form.microsoftReadCalendar,
          write_calendar: form.microsoftWriteCalendar, delete_calendar: form.microsoftDeleteCalendar,
          read_tasks: form.microsoftReadTasks, write_tasks: form.microsoftWriteTasks, delete_tasks: form.microsoftDeleteTasks,
          read_files: form.microsoftReadFiles, write_files: form.microsoftWriteFiles,
          file_access: form.microsoftReadFiles ? 'all' : 'folders'
        }
      }
      if (form.microsoftAuthFlow === 'browser' && form.microsoftClientSecret) payload.client_secret = form.microsoftClientSecret
      if (integration.value) await integrations.updateMicrosoft365(integration.value.id, payload)
      else await integrations.createMicrosoft365(payload)
    } else if (form.integration_type === 'mail') {
      const payload = {
        integration_type: 'mail',
        provider_type: 'imap_smtp',
        name: form.name.trim(),
        imap_host: form.imap_host.trim(),
        imap_port: Number(form.imap_port),
        imap_security: form.imap_security,
        smtp_host: form.smtp_host.trim(),
        smtp_port: Number(form.smtp_port),
        smtp_security: form.smtp_security,
        username: form.username.trim(),
        from_address: form.from_address.trim(),
        signature: form.signature,
        password: form.password,
        enabled: form.enabled
      }
      if (integration.value) await integrations.updateMail(integration.value.id, payload)
      else await integrations.createMail(payload)
    } else if (form.integration_type === 'coding') {
      const payload = {
        name: form.name.trim(),
        baseUrl: form.base_url.trim(),
        username: form.username.trim(),
        password: form.password,
        removePassword: form.removePassword,
        enabled: form.enabled
      }
      if (integration.value) await integrations.updateOpenCode(integration.value.id, payload)
      else await integrations.createOpenCode(payload)
    } else if (form.integration_type === 'support') {
      const payload = {
        name: form.name.trim(),
        baseUrl: form.base_url.trim(),
        username: form.username.trim(),
        password: form.password,
        enabled: form.enabled
      }
      if (integration.value) await integrations.updateTbsDesk(integration.value.id, payload)
      else await integrations.createTbsDesk(payload)
    } else if (form.integration_type === 'music') {
      const payload = {
        integration_type: 'music',
        provider_type: 'sonobin',
        name: form.name.trim(),
        baseUrl: form.base_url.trim(),
        bearerToken: form.bearerToken,
        enabled: form.enabled
      }
      if (integration.value) await integrations.updateSonoBin(integration.value.id, payload)
      else await integrations.createSonoBin(payload)
    } else if (isWebIq.value) {
      const payload = {
        integration_type: form.integration_type,
        name: form.name.trim(), api_key: form.apiKey || null,
        enabled: form.enabled, timeout_seconds: form.readerTimeout
      }
      if (integration.value) await integrations.updateWebIq(integration.value.id, payload)
      else await integrations.createWebIq(payload)
    } else if (form.integration_type === 'webfetch') {
      if (integration.value?.hasCookies && (form.removeCookies || form.cookies.length) && !await confirm('Die gespeicherten Cookies werden durch diese Angaben ersetzt. Fortfahren?', 'Cookies ersetzen?', { okLabel: 'Ersetzen', okColor: 'negative' })) return
      const payload = {
        name: form.name.trim(), base_url: form.base_url.trim(), api_key: form.removeApiKey ? '' : form.apiKey || null, enabled: form.enabled,
        timeout_seconds: form.readerTimeout, remove_overlay: form.removeOverlay,
        cookies: form.removeCookies ? [] : form.cookies.length ? form.cookies : null
      }
      if (integration.value) await integrations.updateWebfetch(integration.value.id, payload)
      else await integrations.createWebfetch(payload)
    } else if (form.integration_type === 'infrastructure') {
      const payload = { name: form.name.trim(), base_url: form.base_url.trim(), api_key: form.apiKey, enabled: form.enabled }
      if (integration.value) await integrations.updateArcane(integration.value.id, payload)
      else await integrations.createArcane(payload)
    } else {
      const payload = {
        integration_type: form.integration_type,
        provider_type: form.provider_type,
        name: form.name.trim(),
        base_url: form.base_url.trim(),
        enabled: form.enabled
      }
      if (form.integration_type === 'calendar') {
        payload.username = form.username.trim()
        payload.password = form.password
        if (integration.value) await integrations.updateCalendar(integration.value.id, payload)
        else await integrations.createCalendar(payload)
      } else if (form.integration_type === 'knowledge') {
        payload.token_id = form.token_id.trim()
        payload.token_secret = form.token_secret
        if (integration.value) await integrations.updateKnowledge(integration.value.id, payload)
        else await integrations.createKnowledge(payload)
      } else if (form.integration_type === 'recipes') {
        payload.token = form.token
        if (integration.value) await integrations.updateRecipes(integration.value.id, payload)
        else await integrations.createRecipes(payload)
      } else if (form.integration_type === 'documents') {
        payload.token = form.token
        if (integration.value) await integrations.updateDocuments(integration.value.id, payload)
        else await integrations.createDocuments(payload)
      } else if (integration.value) await integrations.updateSearch(integration.value.id, payload)
      else await integrations.createSearch(payload)
    }
    const stored = integration.value
      ? integrations.configuredIntegrations.find((item) => item.id === integration.value.id)
      : integrations.configuredIntegrations.find((item) => !previousIds.has(item.id) && item.integrationType === form.integration_type)
    saved.value = JSON.stringify(form)
    testResult.value = ''
    $q.notify({ type: 'positive', message: 'Integration gespeichert' })
    if (stored && !isEditing.value) {
      saving.value = false
      await router.replace({ name: scope.value === 'instance' ? 'admin-integration-edit' : 'settings-integration-edit', params: { integrationId: stored.id } })
    } else if (stored) {
      assignForm(stored)
      if (accessRef.value && !accessRef.value.dirty) await accessRef.value.load()
    }
    else {
      saving.value = false
      await router.replace(listRoute.value)
    }
  } catch {
    // The central API interceptor displays the error; keep the current draft.
  } finally {
    saving.value = false
  }
}

function assignForm(value = null) {
  invalidateDiscovery()
  integration.value = value
  Object.assign(form, defaultForm(), value ? {
    integration_type: value.integrationType,
    provider_type: value.providerType,
    name: value.name,
    base_url: value.config?.baseUrl || '',
    username: value.config?.username || '',
    imap_host: value.config?.imapHost || '',
    imap_port: value.config?.imapPort || 993,
    imap_security: value.config?.imapSecurity || 'tls',
    smtp_host: value.config?.smtpHost || '',
    smtp_port: value.config?.smtpPort || 465,
    smtp_security: value.config?.smtpSecurity || 'tls',
    from_address: value.config?.fromAddress || '',
    signature: value.config?.signature || '',
    microsoftTenantId: value.config?.tenant_id || '',
    microsoftClientId: value.config?.client_id || '',
    microsoftAuthFlow: value.config?.auth_flow || 'device_code',
    microsoftAllowDrafts: value.config?.allow_drafts || false,
    microsoftAllowSend: value.config?.allow_send || false,
    microsoftAllowDelete: value.config?.allow_delete || false,
    microsoftSignatureHtml: value.config?.signature_html || '',
    microsoftReadCalendar: value.config?.read_calendar || false,
    microsoftWriteCalendar: value.config?.write_calendar || false,
    microsoftDeleteCalendar: value.config?.delete_calendar || false,
    microsoftReadTasks: value.config?.read_tasks || false,
    microsoftWriteTasks: value.config?.write_tasks || false,
    microsoftDeleteTasks: value.config?.delete_tasks || false,
    microsoftReadFiles: value.config?.read_files || false,
    microsoftWriteFiles: value.config?.write_files || false,
    microsoftFileAccess: value.config?.file_access || 'folders',
    microsoftFileFolders: [...(value.config?.file_folders || [])],
    password: '',
    removePassword: false,
    token_id: '',
    token_secret: '',
    token: '',
    apiKey: '',
    bearerToken: '',
    readerTimeout: value.config?.timeoutSeconds ?? (value.providerType === 'jina' ? 90 : 30),
    removeOverlay: value.config?.removeOverlay ?? false,
    executionAgentId: value.executionAgentId
      || value.config?.executionAgentId
      || null,
    binaryPath: value.config?.binaryPath || '/usr/bin/openscad',
    enabled: value.enabled
  } : {})
  if (!value) {
    const type = allIntegrationTypes.find((item) => item.value === route.query.type)?.value
    form.integration_type = type || ''
    const provider = providersForType(type).find(item => item.provider === route.query.provider) || providersForType(type)[0]
    form.provider_type = provider?.provider || ''
    form.name = typeof route.query.name === 'string' ? route.query.name : provider?.label || ''
    if (type === 'coding') form.username = 'opencode'
    if (form.provider_type === 'jina') form.base_url = 'https://r.jina.ai'
    if (isWebIq.value) form.readerTimeout = 30
  }
  saved.value = JSON.stringify(form)
  if (['openscad', 'browser'].includes(form.integration_type)) void fetchComputers()
}

async function load() {
  const version = ++loadVersion
  loading.value = true
  loadFailed.value = false
  saved.value = ''
  integration.value = null
  accessOpened.value = section.value === 'permissions'
  setupOpen.value = false
  testResult.value = ''
  invalidateDiscovery()
  try {
    if (scope.value === 'instance' && !auth.isAdmin) return
    integrations.selectScope(scope.value)
    await integrations.fetchCatalog()
    if (version !== loadVersion) return
    await integrations.fetchAll()
    if (version !== loadVersion) return
    const stored = isEditing.value ? integrations.configuredIntegrations.find((item) => item.id === route.params.integrationId) : null
    if (isEditing.value && !stored) { loadFailed.value = true; return }
    assignForm(stored)
  } catch { if (version === loadVersion) loadFailed.value = true }
  finally { if (version === loadVersion) loading.value = false }
}

async function testConnection() {
  if (!integration.value || dirty.value || blocked.value || saving.value || testing.value || microsoftLoginBusy.value) return
  integrations.selectScope(scope.value)
  testing.value = true
  testResult.value = ''
  try {
    testResult.value = (await integrations.testIntegration(integration.value)).message
  } catch { testResult.value = 'Verbindungstest fehlgeschlagen.' }
  finally { testing.value = false }
}

async function confirmDiscardedChanges() {
  if (saving.value || testing.value || accessRef.value?.saving) return false
  if (microsoftLoginBusy.value && !await confirm('Die laufende Microsoft-Anmeldung wird hier nicht weiter abgefragt. Fortfahren?', 'Anmeldung verlassen?', { okLabel: 'Verlassen' })) return false
  if (!dirty.value && !accessRef.value?.dirty) return true
  return confirm('Sollen die ungespeicherten Änderungen verworfen werden?', 'Änderungen verwerfen?', { okLabel: 'Verwerfen' })
}

watch([() => route.name, () => route.params.integrationId, () => route.query.type, () => route.query.name], load, { immediate: true })
watch(showMicrosoftBrowserSetup, async (show) => {
  if (!show || generalSettings.loading) return
  try {
    await generalSettings.fetchSettings()
  } catch {
    // The central API interceptor displays the error.
  }
})
watch(section, (tab) => { if (tab === 'permissions') accessOpened.value = true }, { immediate: true })
watch(form, () => { testResult.value = '' })
onBeforeRouteLeave(confirmDiscardedChanges)
onBeforeRouteUpdate((to, from) => (
  to.name === from.name && to.params.integrationId === from.params.integrationId
  && to.query.type === from.query.type && to.query.name === from.query.name
    ? true : confirmDiscardedChanges()
))
onBeforeUnmount(() => { loadVersion += 1; invalidateDiscovery() })
</script>
