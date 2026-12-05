// Read projected owner CA material for each operation; reuse pooled connections
// while it is unchanged and replace the pool when the root bundle rotates.
use std::{
    io::Read,
    sync::{Arc, Mutex},
    time::Duration,
};
#[derive(Clone)]
pub struct Client {
    path: String,
    cached: Arc<Mutex<Option<(Vec<u8>, reqwest::Client)>>>,
}
impl Client {
    pub fn new(path: String) -> Result<Self, String> {
        let c = Self {
            path,
            cached: Arc::new(Mutex::new(None)),
        };
        c.get()?;
        Ok(c)
    }
    pub fn get(&self) -> Result<reqwest::Client, String> {
        let mut bytes = Vec::new();
        std::fs::File::open(&self.path)
            .map_err(|_| "Kubernetes CA unavailable")?
            .take(1024 * 1024 + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| "Kubernetes CA unreadable")?;
        if bytes.is_empty() || bytes.len() > 1024 * 1024 {
            return Err("Kubernetes CA bundle must be bounded and nonempty".into());
        }
        let mut cache = self
            .cached
            .lock()
            .map_err(|_| "Kubernetes TLS cache unavailable")?;
        if let Some((old, client)) = cache.as_ref() {
            if *old == bytes {
                return Ok(client.clone());
            }
        }
        let roots = reqwest::Certificate::from_pem_bundle(&bytes)
            .map_err(|_| "invalid Kubernetes CA bundle")?;
        if roots.is_empty() {
            return Err("empty Kubernetes CA bundle".into());
        }
        let mut builder = reqwest::Client::builder()
            .tls_built_in_root_certs(false)
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(20))
            .connect_timeout(Duration::from_secs(5));
        for cert in roots {
            builder = builder.add_root_certificate(cert)
        }
        let client = builder
            .build()
            .map_err(|_| "Kubernetes TLS client unavailable")?;
        *cache = Some((bytes, client.clone()));
        Ok(client)
    }
}
