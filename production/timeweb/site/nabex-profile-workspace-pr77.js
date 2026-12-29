/* NABEX_PROFILE_WORKSPACE_MODULE_V1
 * UI-only lazy chunk. State and helper dependencies are explicit.
 * No API calls, authentication actions, billing operations, or listeners run on import.
 */
export function renderProfileWorkspace(ctx) {
  const { state, renderTelegramAuthSlot, escapeHtml, formatUserName, authMethodsLabel } = ctx;
  const user = state.me || null;
  const registerPending = state.authUi.registerPendingEmail || '';
  const linkPending = state.authUi.linkPendingEmail || '';
  if (!user) {
    return `
      <div class="workspace-grid single">
        <div class="workspace-main scroll">
          <div class="profile-card">
            <h4>Вход и регистрация</h4>
            <div style="margin:0 0 16px;">
              ${renderTelegramAuthSlot('profileTelegramLoginMount')}
              <small class="muted" style="display:block; margin-top:10px;">Для пользователей Telegram-бота это основной способ входа.</small>
            </div>
            <div class="actions compact-gap" style="margin-bottom:14px; flex-wrap:wrap;">
              <button class="btn ${state.authUi.profileTab === 'login' ? 'primary' : 'ghost'}" data-action="profile-tab-login">Вход по почте</button>
              <button class="btn ${state.authUi.profileTab === 'register' ? 'primary' : 'ghost'}" data-action="profile-tab-register">Регистрация</button>
            </div>
            ${state.authUi.profileTab === 'login' ? `
              <div class="field-grid two">
                <div class="input-group"><label class="label">Email</label><input id="profile_login_email" type="email" placeholder="name@example.com"></div>
                <div class="input-group"><label class="label">Пароль</label><input id="profile_login_password" type="password" placeholder="Пароль"></div>
              </div>
              <div class="actions compact-gap" style="margin-top:14px;"><button id="profileLoginBtn" class="btn primary">Войти по почте</button></div>
              <small class="muted" style="display:block; margin-top:10px;">Если аккаунт уже существует в Telegram, используй кнопку «Продолжить с Telegram» выше.</small>
            ` : `
              <div class="field-grid two">
                <div class="input-group"><label class="label">Email</label><input id="profile_register_email" type="email" placeholder="name@example.com" value="${escapeHtml(registerPending)}"></div>
                <div class="input-group"><label class="label">Пароль</label><input id="profile_register_password" type="password" placeholder="Минимум 6 символов"></div>
              </div>
              <div class="input-group" style="margin-top:12px;"><label class="label">Повтори пароль</label><input id="profile_register_password2" type="password" placeholder="Повтори пароль"></div>
              <div class="actions compact-gap" style="margin-top:14px;"><button id="profileRegisterStartBtn" class="btn primary">Отправить код</button></div>
              ${registerPending ? `
                <div class="field-grid two" style="margin-top:16px;">
                  <div class="input-group"><label class="label">Код из письма</label><input id="profile_register_code" type="text" inputmode="numeric" placeholder="6 цифр"></div>
                  <div class="input-group"><label class="label">Подтверждение</label><input type="text" value="${escapeHtml(registerPending)}" disabled></div>
                </div>
                <div class="actions compact-gap" style="margin-top:12px;"><button id="profileRegisterConfirmBtn" class="btn secondary">Подтвердить и войти</button></div>
              ` : ''}
              <small class="muted" style="display:block; margin-top:10px;">После подтверждения почты ты сразу войдёшь в аккаунт.</small>
            `}
          </div>
        </div>
      </div>
    `;
  }

  return `
    <div class="workspace-grid single">
      <div class="workspace-main scroll">
        <div class="profile-card">
          <h4>Профиль</h4>
          <div class="tableish">
            <div class="table-row"><span class="muted">Имя</span><span>${escapeHtml(formatUserName(user))}</span><span class="badge muted">account</span></div>
            <div class="table-row"><span class="muted">Способы входа</span><span>${escapeHtml(authMethodsLabel(user))}</span><span class="badge muted">auth</span></div>
            <div class="table-row"><span class="muted">Email</span><span>${escapeHtml(user.email || 'не привязан')}</span><span class="badge ${user.email_verified ? 'ok' : 'warn'}">${user.email_verified ? 'verified' : 'not set'}</span></div>
            <div class="table-row"><span class="muted">Telegram</span><span>${escapeHtml(user.username ? '@' + user.username : (user.linked_telegram_user_id ? `id ${user.linked_telegram_user_id}` : 'не привязан'))}</span><span class="badge ${user.linked_telegram_user_id ? 'ok' : 'muted'}">${user.linked_telegram_user_id ? 'linked' : 'not set'}</span></div>
          </div>
          <div class="actions compact-gap" style="margin-top:14px;">
            ${user.email ? `<button id="profileOpenResetBtn" class="btn secondary">Забыли пароль?</button><button id="profileChangePasswordScrollBtn" class="btn outline">Сменить пароль</button>` : ''}
            <button id="profileLogoutBtn" class="btn ghost">Выйти</button>
          </div>
        </div>

        ${user.email ? `
          <div class="profile-card" id="profileChangePasswordCard" style="margin-top:16px;">
            <h4>Сменить пароль</h4>
            <div class="field-grid two">
              <div class="input-group"><label class="label">Текущий пароль</label><input id="profile_change_current_password" type="password" placeholder="Текущий пароль"></div>
              <div class="input-group"><label class="label">Новый пароль</label><input id="profile_change_new_password" type="password" placeholder="Минимум 6 символов"></div>
            </div>
            <div class="input-group" style="margin-top:12px;"><label class="label">Повтори новый пароль</label><input id="profile_change_new_password2" type="password" placeholder="Повтори новый пароль"></div>
            <div class="actions compact-gap" style="margin-top:14px;"><button id="profileChangePasswordBtn" class="btn primary">Сохранить новый пароль</button></div>
            <small class="muted" style="display:block; margin-top:10px;">Если не помнишь старый пароль, используй восстановление через код на почту.</small>
          </div>
        ` : ''}

        ${!user.email ? `
          <div class="profile-card" style="margin-top:16px;">
            <h4>Привязать email и пароль</h4>
            <div class="field-grid two">
              <div class="input-group"><label class="label">Email</label><input id="profile_link_email" type="email" placeholder="name@example.com" value="${escapeHtml(linkPending)}"></div>
              <div class="input-group"><label class="label">Пароль</label><input id="profile_link_password" type="password" placeholder="Минимум 6 символов"></div>
            </div>
            <div class="input-group" style="margin-top:12px;"><label class="label">Повтори пароль</label><input id="profile_link_password2" type="password" placeholder="Повтори пароль"></div>
            <div class="actions compact-gap" style="margin-top:14px;"><button id="profileLinkEmailStartBtn" class="btn primary">Отправить код</button></div>
            ${linkPending ? `
              <div class="field-grid two" style="margin-top:16px;">
                <div class="input-group"><label class="label">Код из письма</label><input id="profile_link_code" type="text" inputmode="numeric" placeholder="6 цифр"></div>
                <div class="input-group"><label class="label">Email</label><input type="text" value="${escapeHtml(linkPending)}" disabled></div>
              </div>
              <div class="actions compact-gap" style="margin-top:12px;"><button id="profileLinkEmailConfirmBtn" class="btn secondary">Подтвердить привязку</button></div>
            ` : ''}
          </div>
        ` : ''}

        ${!user.linked_telegram_user_id ? `
          <div class="profile-card" style="margin-top:16px;">
            <h4>Привязать Telegram</h4>
            <small class="muted" style="display:block; margin-bottom:12px;">После привязки тот же аккаунт сайта можно будет открывать через Telegram Login.</small>
            <div id="profileTelegramLinkMount" class="telegram-login-mount"></div>
          </div>
        ` : ''}
      </div>
    </div>
  `;
}
