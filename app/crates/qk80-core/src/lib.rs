//! Shared core library for QK80 MK2 Live Display CLI (`qk80`) and native GUI (`qk80-app`).

pub mod canvas;
pub mod config_store;
pub mod daemon;
pub mod ipc;
pub mod lzo1x;
pub mod manifest;
pub mod marketplace;
pub mod paths;
pub mod plugin_host;
pub mod protocol;
pub mod startup;
pub mod transport;
