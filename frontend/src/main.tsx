import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import App from "./App";
import SubscribersPage from "./pages/SubscribersPage";
import ReactionsPage from "./pages/ReactionsPage";
import PostDetailsPage from "./pages/PostDetailsPage";
import PostListPage from "./pages/PostListPage";
import SearchResultsPage from "./pages/SearchResultsPage";
import TagsCloudPage from "./pages/TagsCloudPage";
import TopPostsPage from "./pages/TopPostsPage";
import SubscriberChangesPage from "./pages/SubscriberChangesPage";
import SubscriberDetailsPage from "./pages/SubscriberDetailsPage";
import SubscriberLifecyclePage from "./pages/SubscriberLifecyclePage";
import SummaryPage from "./pages/SummaryPage";
import "./index.css";
import { SMMetricsClient } from "./client/SMMetricsClient";

// Backend base URL comes from /config.json (public/config.json in dev; written
// from the API_BASE_URL env var at container start in production, where "" means
// same origin). Falls back to the local dev backend if the file can't be read.
const DEFAULT_API_BASE_URL = "http://127.0.0.1:8001";

async function loadApiBaseUrl(): Promise<string> {
  try {
    const response = await fetch("/config.json", { cache: "no-store" });
    if (response.ok) {
      const config = await response.json();
      if (typeof config.apiBaseUrl === "string") return config.apiBaseUrl;
    }
  } catch {
    // fall through to the default
  }
  return DEFAULT_API_BASE_URL;
}

loadApiBaseUrl().then((apiBaseUrl) => {
const client = new SMMetricsClient(apiBaseUrl);

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
        <Routes>
          <Route path="/" element={<App />}>
            <Route index element={<SummaryPage metricsClient={client} />} />
            <Route path="summary" element={<Navigate to="/" replace />} />
            <Route path="reactions" element={<ReactionsPage metricsClient={client} />} />
            <Route path="subscribers" element={<SubscribersPage metricsClient={client} />} />
            <Route path="subscribers/:id" element={<SubscriberDetailsPage metricsClient={client} />} />
            <Route path="subscriber-changes" element={<SubscriberChangesPage metricsClient={client} />} />
            <Route path="subscriber-lifecycle" element={<SubscriberLifecyclePage metricsClient={client} />} />
            <Route path="posts" element={<PostListPage metricsClient={client} />} />
            <Route path="search" element={<SearchResultsPage metricsClient={client} />} />
            <Route path="tags" element={<TagsCloudPage metricsClient={client} />} />
            <Route path="top" element={<TopPostsPage metricsClient={client} />} />
            <Route path="posts/:id" element={<PostDetailsPage metricsClient={client} />} />
          </Route>
        </Routes>
    </BrowserRouter>
  </React.StrictMode>
);
});
