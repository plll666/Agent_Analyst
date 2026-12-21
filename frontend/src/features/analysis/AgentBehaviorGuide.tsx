export function AgentBehaviorGuide() {
  return (
    <details className="rounded-card border border-line bg-surface/70 px-5 py-4 text-sm shadow-card">
      <summary className="cursor-pointer font-medium text-fg">
        Что агент исправляет сам и когда нужен ваш ответ
      </summary>
      <div className="mt-4 grid gap-5 @2xl:grid-cols-2">
        <div>
          <h3 className="font-medium text-fg">Агент исправляет свою модель</h3>
          <p className="mt-2 text-xs leading-relaxed text-muted">
            Если проверка находит пропущенную ветвь, неточную цитату или ошибку интерпретации, агент
            может перестроить модель и проверить её повторно. Временные сбои запроса и некорректный
            формат ответа он тоже пробует исправить. Число попыток и время ограничены.
          </p>
        </div>
        <div>
          <h3 className="font-medium text-fg">Вы уточняете постановку</h3>
          <p className="mt-2 text-xs leading-relaxed text-muted">
            Исходный текст агент самостоятельно не меняет. Если для продолжения нужен ответ, он
            задаёт вопрос. Ваше уточнение сохраняется новой версией, прежний текст остаётся в
            истории. Найденное нарушение само по себе не даёт агенту права менять правила.
          </p>
        </div>
      </div>
    </details>
  )
}
