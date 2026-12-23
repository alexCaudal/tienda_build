// Нагрузка «дым»: несколько посетителей одновременно минуту ходят по сайту — без ошибок и медленных ответов.
// Запуск: k6 run -e SITE_URL=https://fintienda.mx checks/k6-smoke.js  (в GitHub — workflow «Проверка живого сайта»)
// Заявок не создаёт и клики по офферам не накручивает: /go/ проверяется без перехода, /api/lead — запросом GET.
import http from "k6/http";
import { check, sleep } from "k6";

const BASE = (__ENV.SITE_URL || "").replace(/\/+$/, "");
// Адрес проверяется в setup(), а не здесь: GitHub-действие сначала «осматривает» файл (k6 inspect) без переменных
// окружения, и ошибка на этом шаге отменяет весь запуск («No valid test files found»).
export function setup() {
  if (!BASE) throw new Error("Задайте SITE_URL, например -e SITE_URL=https://fintienda.mx");
}

export const options = {
  scenarios: {
    visitantes: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: "20s", target: 5 },
        { duration: "40s", target: 5 },
        { duration: "10s", target: 0 },
      ],
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"], // меньше 1% ошибок
    http_req_duration: ["p(95)<1500"], // 95% ответов быстрее 1,5 с
    checks: ["rate>0.99"],
  },
};

const PAGES = ["/", "/emisores/", "/emisores/vexi/", "/emisores/credmex/", "/metodologia/"];

export default function () {
  for (const p of PAGES) {
    const r = http.get(BASE + p, { tags: { name: p } });
    check(r, {
      [`${p}: 200`]: (x) => x.status === 200,
      [`${p}: страница целая`]: (x) => String(x.body || "").includes("</html>"),
    });
    sleep(1);
  }
  const go = http.get(BASE + "/go/credmex/", { redirects: 0, tags: { name: "/go/<oferta>/" } });
  check(go, { "/go/: редирект на оффер": (x) => x.status === 302 && Boolean(x.headers.Location) });
  const api = http.get(BASE + "/api/lead", { tags: { name: "/api/lead" }, responseCallback: http.expectedStatuses(405) });
  check(api, { "/api/lead: функция отвечает": (x) => x.status === 405 });
  sleep(1);
}
