import assert from "node:assert/strict";
import { test } from "node:test";
import { PHASE_PRODUCTION_BUILD } from "next/constants.js";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { COMPANIES_PAGE_SIZE, sliceCompanyPage, totalCompanyPages } =
  testModuleLoader()("lib/companiesDirectory.ts");

test("company page counts round up and leave a first page for empty directories", () => {
  assert.equal(COMPANIES_PAGE_SIZE, 120);
  assert.equal(totalCompanyPages(0), 1);
  assert.equal(totalCompanyPages(120), 1);
  assert.equal(totalCompanyPages(121), 2);
  assert.equal(totalCompanyPages(5453), 46);
});

test("company pages preserve API order and include the remainder", () => {
  const companies = Array.from({ length: 245 }, (_, index) => `company-${245 - index}`);
  const pages = [1, 2, 3].map(page => sliceCompanyPage(companies, page));

  assert.deepEqual(pages.map(items => items.length), [120, 120, 5]);
  assert.deepEqual([...pages[0], ...pages[1], ...pages[2]], companies);
});

test("the companies directory redirects page zero and page one permanently", async () => {
  const configure = testModuleLoader({
    "@opennextjs/cloudflare": { initOpenNextCloudflareForDev() {} },
  }, { __dirname: "frontend" })("next.config.ts").default;
  const redirects = await configure(PHASE_PRODUCTION_BUILD).redirects();
  for (const page of [0, 1]) {
    const rule = redirects.find(({ source }) => source === `/companies/page/${page}`);
    assert.equal(rule?.destination, "/companies");
    assert.equal(rule?.permanent, true);
  }
});

const rootRoute = "app/companies/(directory)/page.tsx";
const paginatedRoute = "app/companies/(directory)/page/[n]/page.tsx";
const component = render => ({ __esModule: true, default: render });
const hidden = component(() => null);
const pageProps = n => ({ params: Promise.resolve({ n }) });

function loadDirectoryRoutes() {
  const companies = Array.from({ length: 121 }, (_, index) => ({
    slug: `company-${index + 1}`,
    name: `Employer ${index + 1}`,
    active_count: 1,
  }));
  const reads = [];
  const cacheWindows = [];
  const load = testModuleLoader({
    react: { ...React, cache: fn => {
      let snapshot;
      return () => snapshot ??= fn();
    } },
    "next/cache": { unstable_cache(fn, _key, options) {
      cacheWindows.push(options.revalidate);
      return fn;
    } },
    "next/link": component(({ href, children }) => React.createElement("a", { href }, children)),
    "next/navigation": {
      notFound() { throw new Error("not found"); },
      redirect(path) { throw new Error("redirect: " + path); },
    },
    "@/components/BuildListingRecovery": { CompaniesBuildRecovery: () => null },
    "@/components/CompanyFavicon": hidden,
    "@/components/ListingFeedback": { ListingSnapshotNotice: () => null },
    "@/components/SourceCompanyCard": hidden,
    "@/components/ui/button": { Button: ({ children }) => children },
  }, {
    async fetch(url) {
      reads.push(url);
      return Response.json(companies);
    },
  });
  return { load, reads, cacheWindows };
}

test("page one renders the marquee, total count, and first 120 company cards", async () => {
  const { load } = loadDirectoryRoutes();
  const route = load(rootRoute);
  const metadata = await route.generateMetadata();
  const html = renderToStaticMarkup(await route.default());
  assert.equal(route.revalidate, 86400);
  assert.equal(metadata.title, "Browse companies hiring");
  assert.equal(metadata.alternates.canonical, "/companies");
  assert.match(html, /Marquee employers/);
  assert.match(html, /121 companies/);
  assert.match(html, /Employer 120<\/h2>/);
  assert.doesNotMatch(html, /Employer 121<\/h2>/);
  assert.equal((html.match(/href="\/companies\/company-/g) ?? []).length, 120);
  assert.match(html, /href="\/companies\/page\/2">Next/);
});

test("page two shares one daily API snapshot for metadata and the directory", async () => {
  const { load, reads, cacheWindows } = loadDirectoryRoutes();
  const route = load(paginatedRoute);
  const props = pageProps("2");
  const metadata = await route.generateMetadata(props);
  const html = renderToStaticMarkup(await route.default(props));
  assert.equal(route.revalidate, 86400);
  assert.deepEqual(Array.from(await route.generateStaticParams()), []);
  assert.equal(metadata.title, "Companies hiring - page 2");
  assert.equal(metadata.alternates.canonical, "/companies/page/2");
  assert.match(html, /Page 2 of 2/);
  assert.match(html, /Employer 121<\/h2>/);
  assert.doesNotMatch(html, /Marquee employers|Employer 120<\/h2>/);
  assert.match(html, /href="\/companies">Previous/);
  assert.equal(reads.length, 1);
  assert.equal(new URL(reads[0]).pathname, "/companies");
  assert.deepEqual(cacheWindows, [86400]);
});

test("the pagination route redirects to page one and returns 404 beyond the last page", async () => {
  const { load, reads } = loadDirectoryRoutes();
  const route = load(paginatedRoute);
  for (const n of ["-1", "0", "1"]) {
    await assert.rejects(route.default(pageProps(n)), /redirect: \/companies$/);
  }
  assert.equal(reads.length, 0);
  const props = pageProps("3");
  assert.equal((await route.generateMetadata(props)).robots.index, false);
  await assert.rejects(route.default(props), /not found/);
  assert.equal(reads.length, 1);
});
