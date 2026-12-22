
(() => {
  const model = document.getElementById('vc-model');
  const duration = document.getElementById('vc-duration');
  const pack = document.getElementById('vc-pack');
  const tokens = document.getElementById('vc-tokens');
  const rubles = document.getElementById('vc-rubles');

  if (![model,duration,pack,tokens,rubles].every(Boolean)) return;

  const money = new Intl.NumberFormat('ru-RU', {
    maximumFractionDigits: 2
  });

  function calculate() {
    const m = model.selectedOptions[0];
    const p = pack.selectedOptions[0];
    const count = Math.ceil(
      Number(duration.value) * Number(m.dataset.rate)
    ) + Number(m.dataset.fee);

    tokens.textContent = String(count);
    rubles.textContent = money.format(
      count * Number(p.dataset.price) / Number(p.value)
    ) + ' ₽';
  }

  function changeModel() {
    const previous = duration.value;
    const values = model.selectedOptions[0]
      .dataset.durations.split(',');

    duration.replaceChildren();

    for (const value of values) {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = value + ' сек.';
      duration.append(option);
    }

    duration.value = values.includes(previous)
      ? previous
      : values.includes('5') ? '5' : values[0];

    calculate();
  }

  model.addEventListener('change', changeModel);
  duration.addEventListener('change', calculate);
  pack.addEventListener('change', calculate);
  changeModel();
})();
