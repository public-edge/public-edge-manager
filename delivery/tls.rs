// Native customer TLS, independent of Gateway API, cert-manager or platform identity.
use axum::Router;
use axum_server::tls_rustls::RustlsConfig;
use std::{
    io::BufReader,
    net::SocketAddr,
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};

fn identity(cert: &Path, key: &Path) -> Result<Arc<rustls::ServerConfig>, String> {
    for path in [cert, key] {
        let m = std::fs::metadata(path).map_err(|_| "TLS file unavailable")?;
        if !m.is_file() || m.len() > 1024 * 1024 {
            return Err("TLS file must be regular and bounded".into());
        }
    }
    let chain = rustls_pemfile::certs(&mut BufReader::new(
        std::fs::File::open(cert).map_err(|_| "TLS certificate unavailable")?,
    ))
    .collect::<Result<Vec<_>, _>>()
    .map_err(|_| "invalid TLS certificate chain")?;
    let key = rustls_pemfile::private_key(&mut BufReader::new(
        std::fs::File::open(key).map_err(|_| "TLS private key unavailable")?,
    ))
    .map_err(|_| "invalid TLS private key")?
    .ok_or("TLS private key missing")?;
    let mut config =
        rustls::ServerConfig::builder_with_protocol_versions(&[&rustls::version::TLS13])
            .with_no_client_auth()
            .with_single_cert(chain, key)
            .map_err(|_| "invalid TLS identity")?;
    config.alpn_protocols = vec![b"h2".to_vec(), b"http/1.1".to_vec()];
    Ok(Arc::new(config))
}

pub async fn serve(
    address: &str,
    cert: Option<String>,
    key: Option<String>,
    app: Router,
) -> Result<(), String> {
    let addr: SocketAddr = address
        .parse()
        .map_err(|_| "listen must be an IP socket address")?;
    match (cert, key) {
        (Some(cert), Some(key)) => {
            let _ = rustls::crypto::ring::default_provider().install_default();
            let cert = PathBuf::from(cert);
            let key = PathBuf::from(key);
            let config = RustlsConfig::from_config(identity(&cert, &key)?);
            let reload = config.clone();
            tokio::spawn(async move {
                let mut interval = tokio::time::interval(Duration::from_secs(30));
                loop {
                    interval.tick().await;
                    match identity(&cert, &key) {
                        Ok(next) => reload.reload_from_config(next),
                        Err(_) => eprintln!("TLS reload rejected; retaining last valid identity"),
                    }
                }
            });
            axum_server::bind_rustls(addr, config)
                .serve(app.into_make_service())
                .await
                .map_err(|_| "TLS server stopped".to_string())
        }
        (None, None) if addr.ip().is_loopback() => {
            let listener = tokio::net::TcpListener::bind(addr)
                .await
                .map_err(|_| "cannot bind product API")?;
            axum::serve(listener, app)
                .await
                .map_err(|_| "product API stopped".to_string())
        }
        (None, None) => Err("non-loopback product API requires TLS cert and key".into()),
        _ => Err("TLS cert and key must both be supplied".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn insecure_external_listener_and_partial_identity_fail_closed() {
        assert!(serve("0.0.0.0:0", None, None, Router::new()).await.is_err());
        assert!(
            serve("127.0.0.1:0", Some("cert".into()), None, Router::new())
                .await
                .is_err()
        );
        assert!(serve("localhost:0", None, None, Router::new())
            .await
            .is_err());
    }
}
