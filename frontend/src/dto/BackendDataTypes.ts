
export interface Subscriber {
    user_id: number;
    username?: string;
    first_name?: string;
    last_name?: string;
    photo_url?: string | null;
    timestamp: string;
}

export interface SubscriberChanges {
    new: Subscriber[];
    removed: Subscriber[];
}

export interface SubscriberLifecycleEntry {
    user_id: number;
    username?: string;
    first_name?: string;
    last_name?: string;
    photo_url?: string | null;
    added: string;
    removed: string | null;
    duration_seconds: number;
}

export interface SubscriberLifecycle {
    past: SubscriberLifecycleEntry[];
    current: SubscriberLifecycleEntry[];
}

export interface TagData {
    id: number;
    name: string;
    probability?: number;
}

export interface TagCloudEntry {
    name: string;
    count: number;
}

export interface PostImage {
    id: number;
    url: string;
}

export interface Post {
    text: string;
    post_id: number;
    views?: number;
    reactions?: number;
    comments?: number;
    title?: string;
    tags?: TagData[];
    images?: PostImage[];
    published_at?: string | null;
}

export interface PostMetricsDataPoint {
    timestamp: string;
    views: number;
 }

export interface PostChange extends Post {
      views_old?: number;
      views_new?: number;
      views_diff?: number;
      reactions_old?: number;
      reactions_new?: number;
      reactions_diff?: number;
      comments_old?: number;
      comments_new?: number;
      comments_diff?: number;
      is_new?: boolean;
}

export interface SimilarPost extends Post {
    similarity: number;
}

export interface SimilarPosts {
    available: boolean;
    posts: SimilarPost[];
}

export interface Digest {
    period: string;
    subscribers: SubscriberChanges;
    posts: PostChange[];
    views_total: number;
    reactions_total: number;
    comments_total: number;
}

// export * as BackendDataTypes from './BackendDataTypes'
export interface MetricSummary {
    total: number;
    change: number;
}

export interface Summary {
    period: string;
    available: boolean;
    from?: string;
    to?: string;
    posts?: {
        total: number;
        new_count: number;
        new: Post[];
    };
    subscribers?: {
        total: number;
        change: number;
        new_count: number;
        removed_count: number;
        new: Subscriber[];
        removed: Subscriber[];
    };
    views?: MetricSummary;
    reactions?: MetricSummary;
    comments?: MetricSummary;
}

export interface LastPost {
    post_id: number | null;
    title: string | null;
    published_at: string | null;
    views: number | null;
    reactions: number | null;
    comments: number | null;
    views_change: number | null;
    reactions_change: number | null;
    comments_change: number | null;
}

export interface Freshness {
    as_of: string | null;
}

export interface SubscriberStint {
    added: string;
    removed: string | null;
    duration_seconds: number;
}

export interface SubscriberNameRecord {
    username?: string;
    first_name?: string;
    last_name?: string;
    first_seen: string;
    last_seen: string;
}

export interface SubscriberDetails {
    user_id: number;
    username?: string;
    first_name?: string;
    last_name?: string;
    photo_url: string | null;
    status: "subscribed" | "left";
    first_seen: string;
    last_seen: string;
    subscribed_since: string | null;
    left_at: string | null;
    stints_count: number;
    rejoin_count: number;
    total_subscribed_seconds: number;
    stints: SubscriberStint[];
    name_history: SubscriberNameRecord[];
}
